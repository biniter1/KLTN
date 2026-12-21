"""Chạy Tầng 2 v2 đầu-cuối: quét tĩnh -> câu hỏi -> agent -> bộ kiểm -> luật -> B0/B1/B3/B4.

    # xem trước câu hỏi, không gọi LLM
    python -m tier2_agent.v2.run --src SRC --layout trial --manifests synth.yaml ob.yaml \\
        --namespace shared-eval --trial-dir TRIALS --out results/tier2_v2/d1 --dry-run

    # chạy thật (khoá do người dùng tự export, không ghi ra file)
    export TIER2_PROVIDER=openai TIER2_MODEL=gpt-4.1-2025-04-14 OPENAI_API_KEY="..."
    python -m tier2_agent.v2.run ... --repeat 3

B3 và B4 dùng CHUNG câu trả lời của agent (B3 chỉ tắt E3 ở bước luật), nên 1 lần chạy agent
cho cả hai. B2 (quy trình cố định) chạy riêng, chưa nối vào đây.

Câu trả lời ghi từng dòng vào `answers_rep<N>.jsonl` ngay khi có; `--resume` bỏ qua câu đã trả lời
(chạy lại sau khi đứt mạng không tốn thêm tiền).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

from ..static.k8s_targets import load_cluster
from ..static.scan import ServiceScan, discover_services, scan_service
from .agent import AgentOutcome, Budget, run_agent
from .evidence import evidence_from_dict
from .llm import StepClient, client_from_env
from .nav_tools import NavTools, TrafficLookup
from .pipeline import Tier1Candidate, build_questions, run_pipeline

EVAL_CONFIGS = ("B0", "B1", "B3", "B4")


def _groups_by_trial(src: Path, layout: str) -> dict[str, dict[str, Path]]:
    if layout == "flat":
        return {"all": discover_services(src, "flat")}
    return {g.name: discover_services(g, "flat") for g in sorted(p for p in src.iterdir() if p.is_dir())}


def evidence_from_record(rec: dict) -> list:
    """Chứng cứ từ 1 dòng answers_rep*.jsonl: chỉ chứng cứ đã nộp hợp lệ mới được dùng."""
    if rec.get("stop_reason") == "submitted" and rec.get("raw_evidence"):
        return [evidence_from_dict(r) for r in rec["raw_evidence"]]
    return [evidence_from_dict({"question_id": rec["question_id"], "verdict": "CANNOT_DETERMINE"})]


def _load_answers(path: Path) -> dict[str, dict]:
    """Câu đã trả lời. Bản ghi `model_error` (lỗi API: mạng, hết credit, 429) KHÔNG tính là đã trả lời,
    để `--resume` hỏi lại thay vì giữ CANNOT_DETERMINE giả."""
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                if rec.get("stop_reason") == "model_error":
                    continue
                out[rec["question_id"]] = rec
    return out


class RunStopped(RuntimeError):
    """Dừng cả lần chạy: lỗi API liên tiếp (vd hết credit) hoặc chạm trần token."""


@dataclass
class Spend:
    max_input_tokens: Optional[int] = None
    price_in: float = 2.0       # USD / 1 triệu token đầu vào (gpt-4.1, 12/2026)
    price_out: float = 8.0
    input_tokens: int = 0
    output_tokens: int = 0
    consecutive_errors: int = 0

    @property
    def usd(self) -> float:
        return self.input_tokens / 1e6 * self.price_in + self.output_tokens / 1e6 * self.price_out


def run_trial(trial: str, services: dict[str, Path], cluster, namespace: str, tier1: list[Tier1Candidate],
              traffic: Optional[TrafficLookup], client: Optional[StepClient], budget: Budget,
              out_dir: Path, repeat: int, resume: bool, max_questions: Optional[int],
              traffic_available: bool, spend: Optional[Spend] = None, rescore: bool = False) -> dict:
    spend = spend or Spend()
    scans: list[ServiceScan] = [scan_service(n, p, cluster, namespace) for n, p in sorted(services.items())]
    questions = build_questions(scans, tier1)
    if max_questions is not None:
        questions = questions[:max_questions]
    by_service = {s.service: s for s in scans}
    summary: dict = {"trial": trial, "services": len(scans), "questions": len(questions),
                     "question_kinds": dict(Counter(q.kind for q in questions)), "reps": []}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "questions.json").write_text(json.dumps([q.to_dict() for q in questions], ensure_ascii=False,
                                                       indent=1), encoding="utf-8")
    reps = range(1, repeat + 1) if client is not None else [0]
    if client is None and rescore:
        reps = sorted(int(f.stem.split("rep")[1]) for f in out_dir.glob("answers_rep*.jsonl")) or [0]
    for rep in reps:
        answers_path = out_dir / f"answers_rep{rep}.jsonl"
        done = _load_answers(answers_path) if (resume or rescore) else {}
        if not resume and not rescore and answers_path.exists():
            answers_path.unlink()
        if client is not None:
            with answers_path.open("a", encoding="utf-8") as fh:
                for q in questions:
                    if q.question_id in done:
                        continue
                    sc = by_service.get(q.service)
                    if sc is None:
                        continue
                    if spend.max_input_tokens is not None and spend.input_tokens >= spend.max_input_tokens:
                        raise RunStopped(f"chạm trần {spend.max_input_tokens} token đầu vào (~{spend.usd:.2f} USD)")
                    outcome: AgentOutcome = run_agent(q, NavTools(sc, traffic), client, budget)
                    spend.input_tokens += outcome.input_tokens
                    spend.output_tokens += outcome.output_tokens
                    rec = outcome.to_dict()
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    fh.flush()
                    print(f"  [{trial} rep{rep}] {q.question_id}: {'/'.join(e.verdict for e in outcome.evidences)} "
                          f"({outcome.stop_reason}, {len(outcome.tool_calls)} tool, {outcome.input_tokens} tok) "
                          f"| tổng ~{spend.usd:.2f} USD", flush=True)
                    if outcome.stop_reason == "model_error":
                        spend.consecutive_errors += 1
                        if spend.consecutive_errors >= 2:
                            raise RunStopped(f"lỗi API 2 lần liên tiếp: {outcome.evidence.note[:200]}")
                        continue
                    spend.consecutive_errors = 0
                    done[q.question_id] = rec
        answers = {qid: evidence_from_record(rec) for qid, rec in done.items()}
        rep_sum = {"rep": rep, "answered": len(done),
                   "stop_reasons": dict(Counter(r["stop_reason"] for r in done.values())),
                   "llm_calls": sum(r["llm_calls"] for r in done.values()),
                   "input_tokens": sum(r["input_tokens"] for r in done.values()),
                   "output_tokens": sum(r["output_tokens"] for r in done.values()), "configs": {}}
        for cfg in EVAL_CONFIGS:
            if cfg in ("B3", "B4") and client is None and not done and not rescore:
                continue
            res = run_pipeline(cfg, scans, tier1, cluster, answers=answers, traffic_available=traffic_available)
            (out_dir / f"result_{cfg}_rep{rep}.json").write_text(
                json.dumps(res.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
            rep_sum["configs"][cfg] = {"groups": res.groups(), "open_questions": len(res.open_questions),
                                       "blind_services": sum(c.blind for c in res.coverage)}
        summary["reps"].append(rep_sum)
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", required=True)
    ap.add_argument("--layout", choices=("flat", "trial"), default="flat")
    ap.add_argument("--manifests", nargs="*", default=[])
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--trial-dir", help="thư mục file trial (08_export); trial-XX.json khớp tên nhóm source")
    ap.add_argument("--window-days", type=int, default=7)
    ap.add_argument("--out", required=True)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="chỉ quét + câu hỏi + B0/B1, không gọi LLM")
    ap.add_argument("--rescore", action="store_true",
                    help="không gọi LLM: chấm lại answers_rep*.jsonl đã có trong --out bằng bộ kiểm/luật hiện tại")
    ap.add_argument("--max-questions", type=int)
    ap.add_argument("--max-tool-calls", type=int, default=Budget.max_tool_calls)
    ap.add_argument("--max-input-tokens", type=int, default=Budget.max_input_tokens)
    ap.add_argument("--trials", help="chỉ chạy các nhóm này (phân cách dấu phẩy)")
    ap.add_argument("--max-total-input-tokens", type=int,
                    help="dừng cả lần chạy khi tổng token đầu vào vượt mức này (giữ tiền)")
    ap.add_argument("--price-in", type=float, default=2.0, help="USD/1M token vào, để in ước tính chi phí")
    ap.add_argument("--price-out", type=float, default=8.0, help="USD/1M token ra")
    args = ap.parse_args(argv)

    cluster = load_cluster(args.manifests, default_namespace=args.namespace) if args.manifests else None
    client = None if (args.dry_run or args.rescore) else client_from_env()
    budget = Budget(max_tool_calls=args.max_tool_calls, max_input_tokens=args.max_input_tokens)
    groups = _groups_by_trial(Path(args.src), args.layout)
    if args.trials:
        keep = set(args.trials.split(","))
        groups = {k: v for k, v in groups.items() if k in keep}
    out = Path(args.out)
    t0 = time.monotonic()
    summaries = []
    spend = Spend(args.max_total_input_tokens, args.price_in, args.price_out)
    for trial, services in groups.items():
        tier1, traffic, available = [], None, False
        if args.trial_dir:
            path = Path(args.trial_dir) / f"{trial}.json"
            if path.exists():
                from ..eval.tier1_bridge import load_trial_tier1
                t1 = load_trial_tier1(path, args.window_days)
                tier1, traffic, available = t1.candidates, t1.traffic, True
            else:
                print(f"  cảnh báo: không có {path}, chạy {trial} không có Tầng 1", file=sys.stderr)
        try:
            s = run_trial(trial, services, cluster, args.namespace, tier1, traffic, client, budget, out / trial,
                          args.repeat, args.resume, args.max_questions, available, spend, args.rescore)
        except RunStopped as exc:
            print(f"\nDỪNG: {exc}\nĐã ghi các câu trả lời xong vào {out}. Chạy lại đúng lệnh này với --resume "
                  f"để tiếp tục (câu lỗi API sẽ được hỏi lại).", file=sys.stderr)
            return 2
        summaries.append(s)
        last = s["reps"][-1]
        print(f"{trial}: {s['services']} service, {s['questions']} câu hỏi {s['question_kinds']}; "
              + "; ".join(f"{c} {v['groups']}" for c, v in last["configs"].items()), flush=True)
    meta = {"args": {k: v for k, v in vars(args).items()}, "seconds": round(time.monotonic() - t0, 1),
            "model": getattr(client, "model", None), "trials": summaries}
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
