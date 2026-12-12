"""Chấm điểm kết quả của `tier2_agent.v2.run` (tách khỏi bước chạy để chấm lại không tốn tiền LLM).

    # D2: nhãn từ exec_oracle
    python -m tier2_agent.eval.report --run-dir results/tier2_v2/d2 --gt-file build/d2/ground_truth.json
    # D1: nhãn ground_truth_synth/trial-*.json
    python -m tier2_agent.eval.report --run-dir results/tier2_v2/d1 --gt-dir infra/ground_truth_synth

In bảng chỉ số cho từng cấu hình × lần chạy, khoảng tin cậy 95% bằng bootstrap theo cụm (trial với
D1, service với D2) và bảng theo archetype/mẫu; ghi `report.json` vào run-dir.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Callable, Optional

from .metrics import MISSING, GTEdge, by_group, cluster_bootstrap, compute

KEY_METRICS = ("candidate_recall", "retained_recall", "recall_R", "unsafe_exclusion_rate", "precision_R",
               "none_in_R", "admin_workload_Q", "open_questions")


def load_gt_file(path: str | Path) -> list[GTEdge]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [GTEdge(e["source"], e["destination"], e["protocol"], e["label"], e.get("pattern", ""), e["source"])
            for e in data["edges"]]


def load_gt_dir(path: str | Path, canonical: Optional[Callable[[str], str]] = None) -> list[GTEdge]:
    """Ground truth D1. `canonical` đổi tên workload sang tên Istio thấy (vd scraper N2 -> vmagent),
    lấy từ manifest đã render (`--manifests synth.yaml`)."""
    c = canonical or (lambda n: n)
    out = []
    for f in sorted(Path(path).glob("*.json")):
        for g in json.loads(f.read_text(encoding="utf-8")):
            out.append(GTEdge(c(g["source"]), c(g["destination"]), g["protocol"], g["label"], g.get("archetype", ""),
                              g.get("trial_id", f.stem)))
    return out


def collect(run_dir: Path) -> dict[tuple[str, int], dict]:
    """(cấu hình, lần chạy) -> {"groups": key->nhóm, "open": số câu hỏi bỏ ngỏ}, gộp mọi trial."""
    out: dict[tuple[str, int], dict] = {}
    for f in sorted(run_dir.rglob("result_*_rep*.json")):
        m = re.match(r"result_(B\d)_rep(\d+)\.json", f.name)
        if not m:
            continue
        cfg, rep = m.group(1), int(m.group(2))
        data = json.loads(f.read_text(encoding="utf-8"))
        slot = out.setdefault((cfg, rep), {"groups": {}, "open": 0})
        for c in data["candidates"]:
            slot["groups"][(c["source"], c["destination"], c["protocol"])] = c["decision"]["group"]
        slot["open"] += len(data.get("open_questions", []))
    return out


def score(run_dir: Path, gt: list[GTEdge], bootstrap: int = 2000) -> dict:
    gt_keys = {g.key for g in gt}
    report = {}
    for (cfg, rep), slot in sorted(collect(run_dir).items()):
        groups = {g.key: slot["groups"].get(g.key, MISSING) for g in gt}
        outside = [(k, v) for k, v in slot["groups"].items() if k not in gt_keys]
        m = compute(gt, groups, outside, slot["open"])
        ci = {}
        for name in ("candidate_recall", "retained_recall", "recall_R", "precision_R"):
            ci[name] = cluster_bootstrap(gt, groups, lambda mm, n=name: mm[n], n=bootstrap)
        report[f"{cfg}_rep{rep}"] = {"metrics": m, "ci95": ci, "by_group": by_group(gt, groups)}
    return report


def _fmt(v) -> str:
    if v is None:
        return "-"
    return f"{v:.3f}" if isinstance(v, float) else str(v)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--gt-file")
    g.add_argument("--gt-dir")
    ap.add_argument("--manifests", nargs="*", default=[],
                    help="manifest đã render (vd synth.yaml) để đổi tên GT sang tên canonical của Istio")
    ap.add_argument("--bootstrap", type=int, default=2000)
    args = ap.parse_args(argv)
    canon = None
    if args.manifests:
        from ..static.k8s_targets import load_cluster

        cluster = load_cluster(args.manifests)
        canon = cluster.canonical_of
    gt = load_gt_file(args.gt_file) if args.gt_file else load_gt_dir(args.gt_dir, canon)
    run_dir = Path(args.run_dir)
    report = score(run_dir, gt, args.bootstrap)
    if not report:
        print("không có file result_*_rep*.json", file=sys.stderr)
        return 1
    print("cấu hình  " + "  ".join(KEY_METRICS))
    for name, r in report.items():
        print(f"{name:9s} " + "  ".join(_fmt(r["metrics"][k]) for k in KEY_METRICS))
    for name, r in report.items():
        ci = r["ci95"]
        print(f"{name}: CI95 " + ", ".join(f"{k}=[{_fmt(v[0])}, {_fmt(v[1])}]" for k, v in ci.items() if v))
    (run_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
