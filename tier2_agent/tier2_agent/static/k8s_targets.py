"""Đọc tài nguyên Kubernetes cho lớp quét tĩnh (TIER2_AGENT_V2.md mục 3.2, 3.4).

Nguồn: file manifest YAML (nhiều document) hoặc JSON của `kubectl get ... -o json`
(dạng `List`). Không gọi API server: lớp quét chạy được offline trên cùng đầu vào
mà admin có (manifest trong repo hoặc bản dump của cụm).

Lấy ra:
- danh mục Service: (namespace, tên) -> các cổng;
- env của từng workload (Deployment/StatefulSet/DaemonSet/Job/CronJob), đã thay
  `configMapKeyRef` và `envFrom.configMapRef`. Giá trị từ Secret KHÔNG được đọc:
  chỉ ghi là `<secret:tên/khoá>`;
- lệnh chạy container (để biết file điểm vào);
- CronJob (tên, lịch) và host của Istio ServiceEntry.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

import yaml

WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"}
SECRET_MARK = "<secret:"
ISTIO_CANONICAL_LABELS = ("service.istio.io/canonical-name", "app.kubernetes.io/name", "app")


@dataclass
class EnvValue:
    value: Optional[str]           # None nếu lấy từ Secret hoặc không phân giải được
    origin: str                    # "env" / "configmap:<tên>/<khoá>" / "secret:<tên>/<khoá>" / "fieldRef"

    @property
    def from_secret(self) -> bool:
        return self.origin.startswith("secret:")


@dataclass
class Workload:
    kind: str
    name: str
    namespace: str
    labels: dict
    env: dict[str, EnvValue] = field(default_factory=dict)
    commands: list[list[str]] = field(default_factory=list)   # command + args mỗi container
    schedule: Optional[str] = None                            # CronJob

    @property
    def app(self) -> str:
        return self.labels.get("app") or self.labels.get("app.kubernetes.io/name") or self.name

    @property
    def canonical(self) -> str:
        """Tên Istio ghi vào metrics (`*_canonical_service`): ưu tiên nhãn
        service.istio.io/canonical-name > app.kubernetes.io/name > app > tên workload."""
        for key in ISTIO_CANONICAL_LABELS:
            if self.labels.get(key):
                return self.labels[key]
        return self.name


@dataclass
class ClusterInfo:
    services: dict[tuple[str, str], list[int]] = field(default_factory=dict)
    workloads: list[Workload] = field(default_factory=list)
    service_entry_hosts: set[str] = field(default_factory=set)
    has_catalog: bool = False

    # ------------------------------------------------------------ tra cứu
    def workload_for(self, service: str, namespace: Optional[str] = None) -> Optional[Workload]:
        """Workload của 1 service nguồn: khớp tên hoặc nhãn app; ưu tiên Deployment."""
        cands = [w for w in self.workloads
                 if (w.name == service or w.app == service)
                 and (namespace is None or w.namespace == namespace)]
        cands.sort(key=lambda w: (w.kind != "Deployment", w.kind != "StatefulSet", w.name != service))
        return cands[0] if cands else None

    def canonical_of(self, service: str, namespace: Optional[str] = None) -> str:
        w = self.workload_for(service, namespace)
        return w.canonical if w else service

    def env_of(self, service: str, namespace: Optional[str] = None) -> dict[str, EnvValue]:
        w = self.workload_for(service, namespace)
        return dict(w.env) if w else {}

    def service_ports(self, namespace: str, name: str) -> Optional[list[int]]:
        return self.services.get((namespace, name))

    def cronjobs_for(self, service: str, namespace: Optional[str] = None) -> list[Workload]:
        return [w for w in self.workloads if w.kind == "CronJob" and (w.name == service or w.app == service)
                and (namespace is None or w.namespace == namespace)]


# ---------------------------------------------------------------- nạp file
def _iter_docs(path: Path) -> Iterable[dict]:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        data = json.loads(text)
        docs = [data]
    else:
        docs = list(yaml.safe_load_all(text))
    for d in docs:
        if not isinstance(d, dict):
            continue
        if d.get("kind") == "List" or ("items" in d and "kind" not in d):
            for item in d.get("items") or []:
                if isinstance(item, dict):
                    yield item
        else:
            yield d


def _pod_spec(doc: dict) -> tuple[dict, dict]:
    """(pod spec, nhãn pod) theo kind."""
    kind = doc.get("kind")
    spec = doc.get("spec") or {}
    if kind == "Pod":
        return spec, (doc.get("metadata") or {}).get("labels") or {}
    if kind == "CronJob":
        tmpl = ((spec.get("jobTemplate") or {}).get("spec") or {}).get("template") or {}
    else:
        tmpl = spec.get("template") or {}
    return tmpl.get("spec") or {}, (tmpl.get("metadata") or {}).get("labels") or {}


def _resolve_env(container: dict, configmaps: dict[tuple[str, str], dict], ns: str) -> dict[str, EnvValue]:
    env: dict[str, EnvValue] = {}
    for src in container.get("envFrom") or []:
        cm = (src.get("configMapRef") or {}).get("name")
        prefix = src.get("prefix") or ""
        if cm:
            for k, v in (configmaps.get((ns, cm)) or {}).items():
                env[prefix + k] = EnvValue(str(v), f"configmap:{cm}/{k}")
        sec = (src.get("secretRef") or {}).get("name")
        if sec:
            # chỉ biết có secret, không biết khoá -> không thêm gì
            pass
    for e in container.get("env") or []:
        name = e.get("name")
        if not name:
            continue
        if "value" in e:
            env[name] = EnvValue(None if e["value"] is None else str(e["value"]), "env")
            continue
        vf = e.get("valueFrom") or {}
        if "configMapKeyRef" in vf:
            ref = vf["configMapKeyRef"]
            data = configmaps.get((ns, ref.get("name"))) or {}
            val = data.get(ref.get("key"))
            env[name] = EnvValue(None if val is None else str(val), f"configmap:{ref.get('name')}/{ref.get('key')}")
        elif "secretKeyRef" in vf:
            ref = vf["secretKeyRef"]
            env[name] = EnvValue(None, f"secret:{ref.get('name')}/{ref.get('key')}")
        else:
            env[name] = EnvValue(None, "fieldRef")
    return env


def load_cluster(paths: Iterable[str | Path], default_namespace: str = "default") -> ClusterInfo:
    """Nạp nhiều file manifest / dump JSON thành 1 ClusterInfo."""
    docs: list[dict] = []
    for p in paths:
        p = Path(p)
        files = sorted(p.rglob("*.y*ml")) + sorted(p.rglob("*.json")) if p.is_dir() else [p]
        for f in files:
            docs.extend(_iter_docs(f))

    def ns_of(d: dict) -> str:
        return (d.get("metadata") or {}).get("namespace") or default_namespace

    configmaps = {(ns_of(d), d["metadata"]["name"]): (d.get("data") or {})
                  for d in docs if d.get("kind") == "ConfigMap" and d.get("metadata", {}).get("name")}
    info = ClusterInfo()
    for d in docs:
        kind = d.get("kind")
        meta = d.get("metadata") or {}
        if kind == "Service" and meta.get("name"):
            ports = [int(p["port"]) for p in (d.get("spec") or {}).get("ports") or [] if "port" in p]
            info.services[(ns_of(d), meta["name"])] = ports
            info.has_catalog = True
        elif kind == "ServiceEntry":
            for h in (d.get("spec") or {}).get("hosts") or []:
                info.service_entry_hosts.add(str(h))
        elif kind in WORKLOAD_KINDS and meta.get("name"):
            pod_spec, pod_labels = _pod_spec(d)
            labels = dict(meta.get("labels") or {})
            labels.update(pod_labels)
            w = Workload(kind=kind, name=meta["name"], namespace=ns_of(d), labels=labels,
                         schedule=(d.get("spec") or {}).get("schedule") if kind == "CronJob" else None)
            for c in (pod_spec.get("containers") or []) + (pod_spec.get("initContainers") or []):
                w.env.update(_resolve_env(c, configmaps, w.namespace))
                cmd = [str(x) for x in (c.get("command") or []) + (c.get("args") or [])]
                if cmd:
                    w.commands.append(cmd)
            info.workloads.append(w)
    return info
