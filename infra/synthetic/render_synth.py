"""
Sinh manifest K8s cho đợt dữ liệu mới (DOT_DU_LIEU_MOI.md mục 2, 4): mọi service cấy của
15 trial + kho dữ liệu dùng chung (Redis, Postgres), cùng namespace với Online Boutique.

    python render_synth.py --manifest build/manifest.json | kubectl apply -f -

- 1 image `kltn-synth:1` (build trên VM, `kind load`), `imagePullPolicy: IfNotPresent`.
- Mỗi service cấy: ServiceAccount riêng + Deployment + Service (8080, appProtocol http).
  Nhãn `test-harness=true` (orchestrator đọc startTime), `synth-trial=<trial>`.
- Biến env địa chỉ CHỈ có ở cạnh `in_config` (A1, A2, A4, A6). Lệnh chạy không chứa địa chỉ.
- Scraper (N2) mang nhãn `app.kubernetes.io/name=vmagent` -> cluster_context coi là monitoring.
- Request nhỏ (10m/64Mi) để 75+ pod vừa kind 3 node trên 4 OCPU.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from codegen import address_value  # noqa: E402
from synth_pool import DATASTORES, NAMESPACE, SYNTH_PORT, SynthEdge, Archetype, Label  # noqa: E402

IMAGE = "kltn-synth:1"
PG_SECRET = "synth-pg"
_RESOURCES = {"requests": {"cpu": "10m", "memory": "64Mi"}, "limits": {"cpu": "200m", "memory": "192Mi"}}


def _edge_from_row(row: dict) -> SynthEdge:
    fields = {k: row[k] for k in SynthEdge.__dataclass_fields__ if k in row}
    fields["archetype"] = Archetype(row["archetype"])
    fields["label"] = Label(row["label"])
    return SynthEdge(**fields)


def _service_account(name: str, trial_id: str) -> dict:
    return {"apiVersion": "v1", "kind": "ServiceAccount",
            "metadata": {"name": name, "namespace": NAMESPACE, "labels": {"synth-trial": trial_id}}}


# Istio đặt `canonical_service` theo nhãn pod, ưu tiên: service.istio.io/canonical-name >
# app.kubernetes.io/name > app > tên workload. Scraper (N2) mang app.kubernetes.io/name=vmagent
# nên trong metrics MỌI scraper hiện là `vmagent` (đã xác nhận trên cụm 12/12: 15 series
# source_canonical_service="vmagent", source_principal = SA thật của từng scraper).
ISTIO_CANONICAL_LABELS = ("service.istio.io/canonical-name", "app.kubernetes.io/name", "app")


def istio_canonical_name(labels: dict, workload_name: str) -> str:
    for key in ISTIO_CANONICAL_LABELS:
        if labels.get(key):
            return labels[key]
    return workload_name


def pod_labels(svc: dict, trial_id: str) -> dict:
    labels = {"app": svc["name"], "test-harness": "true", "synth-trial": trial_id}
    if svc["role"] == "scraper":
        labels["app.kubernetes.io/name"] = "vmagent"
    return labels


def canonical_names(manifest: list[dict]) -> dict[str, str]:
    """Tên workload -> tên canonical mà Istio ghi vào metrics."""
    return {s["name"]: istio_canonical_name(pod_labels(s, t["trial_id"]), s["name"])
            for t in manifest for s in t["services"]}


def _deployment(svc: dict, trial_id: str, edges: list[SynthEdge]) -> dict:
    name = svc["name"]
    rng = random.Random(f"env/{trial_id}/{name}")
    env = [{"name": "SYNTH_TRIAL", "value": trial_id}, {"name": "SYNTH_SERVICE", "value": name}]
    for e in edges:
        if e.in_config and e.env_var:
            env.append({"name": e.env_var, "value": address_value(e, rng)})
    if any(e.destination.startswith("postgres") for e in edges):
        env.append({"name": "PGPASSWORD", "valueFrom": {"secretKeyRef": {"name": PG_SECRET, "key": "password"}}})
    labels = pod_labels(svc, trial_id)
    return {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels},
        "spec": {
            "replicas": 1,
            "selector": {"matchLabels": {"app": name}},
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "serviceAccountName": name,
                    "containers": [{
                        "name": "app", "image": IMAGE, "imagePullPolicy": "IfNotPresent",
                        "command": ["python", f"/app/src/{trial_id}/{name}/main.py"],
                        "env": env,
                        "ports": [{"name": "http", "containerPort": SYNTH_PORT}],
                        "readinessProbe": {"httpGet": {"path": "/healthz", "port": SYNTH_PORT},
                                           "periodSeconds": 30},
                        "resources": _RESOURCES,
                    }],
                },
            },
        },
    }


def _service(name: str, trial_id: str) -> dict:
    return {"apiVersion": "v1", "kind": "Service",
            "metadata": {"name": name, "namespace": NAMESPACE, "labels": {"synth-trial": trial_id}},
            "spec": {"selector": {"app": name},
                     "ports": [{"name": "http", "port": SYNTH_PORT, "targetPort": SYNTH_PORT, "appProtocol": "http"}]}}


def datastore_manifests() -> list[dict]:
    docs = [{"apiVersion": "v1", "kind": "Secret", "metadata": {"name": PG_SECRET, "namespace": NAMESPACE},
             "type": "Opaque", "stringData": {"password": "synth-not-a-real-secret"}}]
    specs = {
        "redis-store": ("redis:7-alpine", [], DATASTORES["redis-store"][0]),
        "postgres-store": ("postgres:16-alpine", [
            {"name": "POSTGRES_USER", "value": "app"}, {"name": "POSTGRES_DB", "value": "app"},
            {"name": "POSTGRES_PASSWORD", "valueFrom": {"secretKeyRef": {"name": PG_SECRET, "key": "password"}}}],
            DATASTORES["postgres-store"][0]),
    }
    for name, (image, env, port) in specs.items():
        docs.append(_service_account(name, "shared"))
        docs.append({
            "apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": name, "namespace": NAMESPACE, "labels": {"app": name}},
            "spec": {"replicas": 1, "selector": {"matchLabels": {"app": name}},
                     "template": {"metadata": {"labels": {"app": name}},
                                  "spec": {"serviceAccountName": name, "containers": [{
                                      "name": name.split("-")[0], "image": image, "env": env,
                                      "ports": [{"containerPort": port}],
                                      "resources": {"requests": {"cpu": "50m", "memory": "128Mi"},
                                                    "limits": {"cpu": "500m", "memory": "512Mi"}}}]}}}})
        docs.append({"apiVersion": "v1", "kind": "Service",
                     "metadata": {"name": name, "namespace": NAMESPACE},
                     "spec": {"selector": {"app": name},
                              "ports": [{"name": "tcp", "port": port, "targetPort": port, "appProtocol": "tcp"}]}})
    return docs


def render(manifest: list[dict], with_datastores: bool = True) -> list[dict]:
    docs = datastore_manifests() if with_datastores else []
    for trial in manifest:
        edges = [_edge_from_row(r) for r in trial["edges"]]
        for svc in trial["services"]:
            own = [e for e in edges if e.source == svc["name"]]
            docs += [_service_account(svc["name"], trial["trial_id"]),
                     _deployment(svc, trial["trial_id"], own),
                     _service(svc["name"], trial["trial_id"])]
    return docs


def to_yaml(docs: list[dict]) -> str:
    try:
        import yaml

        return yaml.safe_dump_all(docs, sort_keys=False)
    except ImportError:  # JSON hợp lệ là YAML hợp lệ
        return "\n---\n".join(json.dumps(d, indent=2) for d in docs) + "\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--manifest", required=True, help="manifest.json do synth_pool sinh")
    p.add_argument("--no-datastores", action="store_true")
    args = p.parse_args(argv)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    sys.stdout.write(to_yaml(render(manifest, with_datastores=not args.no_datastores)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
