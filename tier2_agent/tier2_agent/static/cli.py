"""Chạy lớp quét tĩnh + cấu hình B1 trên 1 cây source, ghi JSON.

    python -m tier2_agent.static.cli --src infra/synthetic/build/src --layout trial \\
        --manifests infra/synthetic/build/synth.yaml ob.yaml --namespace shared-eval \\
        --out results/tier2_v2/scan_d1.json [--gt-dir infra/ground_truth_synth]

Không cần cụm, không cần LLM. `--manifests` nhận file YAML/JSON hoặc thư mục (vd bản
`kubectl get deploy,svc,cm,cronjob -A -o json` lấy từ VM).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..v2.pipeline import run_pipeline
from .k8s_targets import load_cluster
from .scan import discover_services, scan_all


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", required=True)
    ap.add_argument("--layout", choices=("flat", "trial"), default="flat")
    ap.add_argument("--manifests", nargs="*", default=[])
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--gt-dir", help="thư mục ground truth (*.json) để in bảng theo archetype")
    args = ap.parse_args(argv)

    cluster = load_cluster(args.manifests, default_namespace=args.namespace) if args.manifests else None
    scans = scan_all(discover_services(args.src, args.layout), cluster, args.namespace)
    b1 = run_pipeline("B1", scans, [], cluster, traffic_available=False)
    out = {"scans": [s.to_dict() for s in scans], "b1_source_only": b1.to_dict()}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

    sites = [s for sc in scans for s in sc.call_sites]
    by = {}
    for s in sites:
        by[(s.status, s.reachability.status)] = by.get((s.status, s.reachability.status), 0) + 1
    print(f"{len(scans)} service, {len(sites)} điểm gọi: " +
          ", ".join(f"{a}/{b}={n}" for (a, b), n in sorted(by.items())))
    print(f"B1 (chỉ source, chưa có traffic): {b1.groups()}, câu hỏi bỏ ngỏ {len(b1.open_questions)}, "
          f"service mù {sum(c.blind for c in b1.coverage)}")
    if args.gt_dir:
        from ..eval.archetypes import archetype_table, load_gt
        for row in archetype_table(b1, load_gt(args.gt_dir, cluster.canonical_of if cluster else None)):
            print("  " + "  ".join(str(x) for x in row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
