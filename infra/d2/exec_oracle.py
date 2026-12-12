"""Lấy nhãn D2 bằng CHẠY THẬT code của từng service (TIER2_AGENT_V2.md mục 9.3).

    python3 exec_oracle.py --d2 build/d2

Mỗi service chạy trong 1 tiến trình con riêng (`python -I`), sys.path chỉ gồm thư mục `fakes/`
(requests/httpx/grpc/redis/psycopg giả) và source của service; `socket.create_connection` bị vá.
Không có kết nối mạng thật nào. Env lấy từ Deployment trong manifests.yaml (kể cả ConfigMap).

Điểm vào được chạy: import `main` (chạy code cấp module của mọi module được import), rồi gọi
MỌI job và route đã đăng ký trong `runtime`, dưới 3 ngày giả: ngày thường, cuối tháng, cuối quý
(để cạnh theo lịch cũng hiện ra). Không chạy file test, không gọi hàm không được đăng ký.

Nhãn: cặp (nguồn, đích, giao thức) có ít nhất 1 lần kết nối = DEP. Mẫu âm trong design.json
mà đích KHÔNG bị kết nối = NONE. Mẫu âm mà đích LẠI bị kết nối -> lỗi bộ sinh, dừng.

Phân tích địa chỉ ở đây viết riêng, KHÔNG dùng code của tier2 (nhãn không được phụ thuộc vào
chính hệ thống đang được đánh giá).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

HERE = Path(__file__).resolve().parent
FAKES = HERE / "fakes"
DATES = ["2026-03-17", "2026-04-30", "2026-03-31"]   # thường, cuối tháng, cuối quý

BOOTSTRAP = r'''
import datetime, json, os, socket, sys
fakes, root, dates = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
sys.path[:0] = [fakes, root]
import _probe
def _conn(address, *a, **k):
    _probe.record("SOCKET", host=address[0], port=int(address[1]))
    raise ConnectionRefusedError("d2 offline")
socket.create_connection = _conn
errors = []
import runtime
for i, d in enumerate(dates):
    day = datetime.date.fromisoformat(d)
    runtime.clock.today = (lambda day=day: day)
    if i == 0:
        try:
            import main  # noqa: F401
        except Exception as exc:
            errors.append(f"import main: {type(exc).__name__}: {exc}")
    for name, fn in list(runtime.JOBS.items()) + list(runtime.ROUTES.items()):
        try:
            fn()
        except Exception as exc:
            errors.append(f"{d} {name}: {type(exc).__name__}: {exc}")
print(json.dumps({"events": _probe.EVENTS, "errors": errors}))
'''


def parse_event(ev: dict, namespace: str) -> tuple[str, int, str]:
    """(service đích, cổng, giao thức) từ 1 sự kiện kết nối."""
    kind = ev["kind"]
    proto = {"HTTP": "HTTP", "GRPC": "GRPC"}.get(kind, "TCP")
    host, port = ev.get("host"), ev.get("port")
    addr = ev.get("address")
    if addr is not None:
        addr = str(addr)
        if kind == "POSTGRES" and "://" not in addr:
            kv = dict(p.split("=", 1) for p in addr.split() if "=" in p)
            host, port = kv.get("host"), int(kv.get("port", 5432))
        elif kind == "GRPC" and "://" not in addr:
            host, _, p = addr.rpartition(":")
            port = int(p)
        else:
            u = urlsplit(addr)
            host = u.hostname
            port = u.port or {"http": 80, "https": 443, "redis": 6379, "postgresql": 5432}.get(u.scheme)
    host = str(host).lower()
    for suffix in (f".{namespace}.svc.cluster.local", f".{namespace}.svc", f".{namespace}"):
        if host.endswith(suffix):
            host = host[: -len(suffix)]
    return host, int(port), proto


def env_of(docs: list[dict], service: str) -> dict[str, str]:
    cms = {d["metadata"]["name"]: d.get("data") or {} for d in docs if d.get("kind") == "ConfigMap"}
    for d in docs:
        if d.get("kind") == "Deployment" and d["metadata"]["name"] == service:
            env = {}
            for e in d["spec"]["template"]["spec"]["containers"][0].get("env") or []:
                if "value" in e:
                    env[e["name"]] = e["value"]
                else:
                    ref = e["valueFrom"]["configMapKeyRef"]
                    env[e["name"]] = cms[ref["name"]][ref["key"]]
            return env
    return {}


def run_service(root: Path, env: dict[str, str]) -> dict:
    child_env = {"PATH": os.environ.get("PATH", ""), "D2_SERVICE_ROOT": str(root.resolve()),
                 "PYTHONDONTWRITEBYTECODE": "1", **env}
    proc = subprocess.run([sys.executable, "-I", "-c", BOOTSTRAP, str(FAKES), str(root.resolve()), json.dumps(DATES)],
                          capture_output=True, text=True, timeout=60, env=child_env, cwd=str(root))
    if proc.returncode != 0:
        raise RuntimeError(f"{root.name}: tiến trình con lỗi\n{proc.stderr[-2000:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def build_ground_truth(d2: Path) -> dict:
    design = json.loads((d2 / "design.json").read_text())
    ns = design["namespace"]
    docs = list(yaml.safe_load_all((d2 / "manifests.yaml").read_text()))
    edges: dict[tuple, dict] = {}
    report = {}
    for svc in sorted(design["services"]):
        out = run_service(d2 / "src" / svc, env_of(docs, svc))
        report[svc] = {"events": len(out["events"]), "errors": out["errors"]}
        for ev in out["events"]:
            dst, port, proto = parse_event(ev, ns)
            key = (svc, dst, proto)
            e = edges.setdefault(key, {"source": svc, "destination": dst, "port": port, "protocol": proto,
                                       "label": "DEP", "sites": []})
            site = f'{ev["file"]}:{ev["line"]}'
            if site not in e["sites"]:
                e["sites"].append(site)
    gt = list(edges.values())
    conflicts = []
    for svc, items in design["services"].items():
        for it in items:
            key = (svc, it["destination"], it["protocol"])
            if it["intended"] == "NONE":
                if key in edges:
                    conflicts.append(f"{svc}: mẫu âm {it['pattern']} -> {it['destination']} lại có kết nối")
                else:
                    gt.append({"source": svc, "destination": it["destination"], "port": it["port"],
                               "protocol": it["protocol"], "label": "NONE", "sites": []})
            elif key not in edges:
                conflicts.append(f"{svc}: mẫu dương {it['pattern']} -> {it['destination']} không có kết nối")
    if conflicts:
        raise RuntimeError("bộ sinh D2 sai:\n" + "\n".join(conflicts))
    pattern_of = {(svc, it["destination"], it["protocol"]): it["pattern"]
                  for svc, items in design["services"].items() for it in items}
    for e in gt:
        e["pattern"] = pattern_of.get((e["source"], e["destination"], e["protocol"]), "unplanned")
    gt.sort(key=lambda e: (e["source"], e["destination"], e["protocol"]))
    return {"namespace": ns, "dates": DATES, "edges": gt, "run_report": report}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--d2", required=True)
    args = ap.parse_args(argv)
    d2 = Path(args.d2)
    gt = build_ground_truth(d2)
    (d2 / "ground_truth.json").write_text(json.dumps(gt, ensure_ascii=False, indent=1), encoding="utf-8")
    labels = {}
    for e in gt["edges"]:
        labels[e["label"]] = labels.get(e["label"], 0) + 1
    errs = sum(len(r["errors"]) for r in gt["run_report"].values())
    print(f"{len(gt['edges'])} cạnh {labels}; lỗi khi chạy điểm vào: {errs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
