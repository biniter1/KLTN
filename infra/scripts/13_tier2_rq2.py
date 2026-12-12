"""
RQ2 (docs/design/DOT_DU_LIEU_MOI.md mục 5): đưa THẲNG mọi cạnh A3–A7 vào Tầng 2 phương án A
(`tier2_agent.fixed_pipeline`), bất kể Tầng 1 xếp đâu, rồi chấm theo loại cạnh.

Chạy OFFLINE trên dữ liệu đã đóng băng (không cần cụm):
  - lưu lượng: cộng các series trong trial-XX.json của đúng cặp (count, số ngày, giao thức);
  - config: bản ghi config_evidence của cặp (finding tốt nhất + tên biến env);
  - source: thư mục `infra/synthetic/build/src/<trial>/<service>` (cùng bản đã đóng vào image).

    export OPENAI_API_KEY=...   # hoặc ANTHROPIC_API_KEY
    python3 13_tier2_rq2.py --trial-dir ../trial_data_synth --src-root ../synthetic/build/src \\
        --provider openai --model <tên model> --out ../../results/tier2_rq2
    # thêm --repeat-sample 20 --runs 3 để đo độ dao động trên 20 cạnh

Đầu ra: rq2_edges.jsonl (mỗi phiên 1 dòng, kèm đoạn mã + nhãn + trích dẫn) và rq2_summary.json.
Không bịa số: phiên lỗi được ghi lỗi và tính là INSUFFICIENT_BASIS.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tier1_inference"), str(ROOT / "tier2_agent")]

from tier1.eval_synth import wilson  # noqa: E402
from tier2_agent.fixed_pipeline import EdgeQuery, run_fixed  # noqa: E402

RQ2_ARCHETYPES = ("A3_SPARSE", "A4_DORMANT_CONFIG", "A5_DORMANT_CODE", "A6_STALE", "A7_SPURIOUS")
_FINDING_RANK = {"FOUND_STRUCTURAL": 0, "FOUND_EMBEDDED": 1, "FOUND_UNRESOLVED": 2}


class FrozenTraffic:
    """Lưu lượng của cặp lấy từ trial JSON đã export (cửa sổ = cửa sổ thu 7 ngày)."""

    def __init__(self, series: list[dict]):
        self._by_pair: dict[str, list[dict]] = defaultdict(list)
        for s in series:
            key = "|".join((s["source_namespace"], s["source_canonical_service"],
                            s["destination_namespace"], s["destination_canonical_service"]))
            self._by_pair[key].append(s)

    def fetch_extended_window(self, edge: str, window_days: int) -> dict:
        rows = self._by_pair.get(edge, [])
        days = sorted({d for r in rows for d in (r.get("traffic_days") or [])})
        return {"count": int(sum(r.get("count", 0) for r in rows)), "distinct_days": len(days),
                "traffic_days": days, "protocols": sorted({r.get("protocol") for r in rows if r.get("protocol")})}


def _config_for(pair: str, records: list[dict]) -> tuple:
    src_ns, src, dst_ns, dst = pair.split("|")
    mine = [r for r in records if (r["source_namespace"], r["source_canonical_service"],
                                   r["destination_namespace"], r["destination_canonical_service"]) == (src_ns, src, dst_ns, dst)]
    if not mine:
        return None, None, []
    best = min(mine, key=lambda r: _FINDING_RANK.get(r["config_finding"], 9))
    env = sorted({ref["key"] for r in mine for ref in (r.get("evidence_refs") or [])
                  if ref.get("source_kind") in ("env", "envFrom", "init_env") and ref.get("key")})
    return best["config_finding"], best.get("unresolved_reason"), env


def build_queries(trial: dict) -> list[tuple[EdgeQuery, dict]]:
    out = []
    for pair, meta in sorted((trial.get("ground_truth_labels") or {}).items()):
        if meta.get("archetype") not in RQ2_ARCHETYPES:
            continue
        finding, reason, env = _config_for(pair, trial.get("config_evidence", []))
        src_ns, src, dst_ns, dst = pair.split("|")
        out.append((EdgeQuery(src_ns, src, dst_ns, dst, config_finding=finding, config_unresolved_reason=reason,
                              config_env_vars=env), meta))
    return out


def summarize(rows: list[dict]) -> dict:
    by_arch: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        if r["run"] == 0:
            by_arch[r["archetype"]][r["final_status"]] += 1
    first = [r for r in rows if r["run"] == 0]
    dep = [r for r in first if r["label"] == "DEP"]
    none = [r for r in first if r["label"] == "NONE"]
    summary = {
        "n": {"DEP": len(dep), "NONE": len(none)},
        "dep_confident": vars(wilson(sum(r["final_status"] == "CONFIDENT" for r in dep), len(dep))),
        "dep_rejected": sum(r["final_status"] == "REJECTED_WITH_EVIDENCE" for r in dep),
        "none_confident_fp": vars(wilson(sum(r["final_status"] == "CONFIDENT" for r in none), len(none))),
        "none_rejected": sum(r["final_status"] == "REJECTED_WITH_EVIDENCE" for r in none),
        "by_archetype": {a: dict(c) for a, c in sorted(by_arch.items())},
        "llm_errors": sum(1 for r in rows if r.get("llm_error")),
        "llm_calls": sum(1 for r in rows if r.get("llm_called")),
        "tokens": {"input": sum((r.get("llm_usage") or {}).get("input_tokens", 0) for r in rows),
                   "output": sum((r.get("llm_usage") or {}).get("output_tokens", 0) for r in rows)},
    }
    repeated = defaultdict(set)
    for r in rows:
        repeated[(r["trial_id"], r["edge_key"])].add(r["final_status"])
    multi = {k: v for k, v in repeated.items() if any(r["run"] > 0 and (r["trial_id"], r["edge_key"]) == k for r in rows)}
    summary["stability"] = {"edges_repeated": len(multi), "edges_changed": sum(1 for v in multi.values() if len(v) > 1)}
    return summary


def make_labeler(provider: str, model: str):
    from tier2_agent.llm.labeling import AnthropicLabeler, OpenAILabeler

    if provider == "openai":
        return OpenAILabeler(os.environ["OPENAI_API_KEY"], model)
    return AnthropicLabeler(os.environ["ANTHROPIC_API_KEY"], model)


def run(trial_dir: Path, src_root: Path, labeler, *, runs: int = 1, repeat_sample: int = 0, seed: int = 7) -> list[dict]:
    rows = []
    jobs = []
    for path in sorted(trial_dir.glob("trial-*.json")):
        trial = json.loads(path.read_text(encoding="utf-8"))
        traffic = FrozenTraffic(trial.get("traffic_series", []))
        tid = trial["trial_id"]
        dirs = {p.name: str(p) for p in (src_root / tid).iterdir() if p.is_dir()} if (src_root / tid).is_dir() else {}
        for q, meta in build_queries(trial):
            jobs.append((tid, q, meta, traffic, dirs))
    repeat_keys = set()
    if runs > 1 and repeat_sample:
        repeat_keys = {(j[0], j[1].edge_key) for j in random.Random(seed).sample(jobs, min(repeat_sample, len(jobs)))}
    for tid, q, meta, traffic, dirs in jobs:
        n_runs = runs if (runs > 1 and (not repeat_sample or (tid, q.edge_key) in repeat_keys)) else 1
        for k in range(n_runs):
            res = run_fixed(q, source_dirs=dirs, traffic=traffic, labeler=labeler)
            row = res.to_dict()
            row.update(trial_id=tid, run=k, label=meta["label"], archetype=meta["archetype"])
            rows.append(row)
    return rows


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--trial-dir", required=True, type=Path)
    p.add_argument("--src-root", required=True, type=Path)
    p.add_argument("--provider", choices=("openai", "anthropic"), default="openai")
    p.add_argument("--model", required=True)
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--repeat-sample", type=int, default=0, help="chỉ lặp --runs lần trên N cạnh bốc ngẫu nhiên")
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args(argv)
    rows = run(args.trial_dir, args.src_root, make_labeler(args.provider, args.model),
               runs=args.runs, repeat_sample=args.repeat_sample)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "rq2_edges.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                              encoding="utf-8")
    summary = summarize(rows)
    summary.update(provider=args.provider, model=args.model)
    (args.out / "rq2_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
