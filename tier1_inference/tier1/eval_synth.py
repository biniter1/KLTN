"""
Đánh giá đợt dữ liệu mới (docs/design/DOT_DU_LIEU_MOI.md mục 5, RQ1) — ground truth 3 nhãn.

Với mỗi phương pháp (Tầng 1, B1, B2) và mỗi cạnh có nhãn, xét 2 kết cục nhị phân:
  - `reached`  : cặp có tới tay admin không (Tầng 1: mọi cạnh nó dựng được — đề xuất cho phép
                 hoặc cần review; B1/B2: không có khái niệm review, chỉ cặp dự đoán dương).
  - `allowed`  : cặp có được TỰ ĐỀ XUẤT CHO PHÉP không (STRONG, hoặc monitoring đã xác minh).

Chỉ số:
  - DEP:          `missed` = không tới tay admin (FN nguy hiểm — sẽ bị chặn);
                  `auto` = được tự đề xuất cho phép.
  - NONE:         `allow_fp` = bị tự đề xuất cho phép (FP mở thừa không ai xem).
  - ALLOW_NONDEP: báo riêng (có được cho phép không) — KHÔNG vào P/R.
  - `review_size` = cặp admin phải xem (tới tay admin mà không được tự cho phép).
  - Cặp tới tay admin nhưng KHÔNG có trong nhãn -> `unlabeled` (liệt kê để gán tay, không giấu).

Kiểm định: McNemar exact bắt cặp THEO CẠNH (Tầng 1 vs B1, Tầng 1 vs B2) cho `reached` trên
DEP và `allowed` trên NONE — thay Wilcoxon theo trial (trial chạy cùng cụm cùng tuần, không
độc lập; đợt 02/11 cho p = 1,0 vì hiệu số bằng 0). Tỉ lệ kèm khoảng tin cậy Wilson 95%.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from .baseline import run_baseline_b1, run_baseline_b2
from .config import EXPERIMENT_CONFIG, ScoringConfig
from .evaluation import _is_suggested_allow, predicted_positive_pairs
from .pipeline import run_tier1
from .schema import DependencyEdgeResult
from .trial_io import LoadedTrial, load_trial

METHODS = ("tier1", "b1", "b2")


# ---------------------------------------------------------------- thống kê
@dataclass
class Proportion:
    k: int
    n: int
    rate: float
    low: float
    high: float


def wilson(k: int, n: int, z: float = 1.959963984540054) -> Proportion:
    """Khoảng tin cậy Wilson 95% cho tỉ lệ k/n (đúng cả khi k = 0 hoặc k = n)."""
    if n == 0:
        return Proportion(k, n, 0.0, 0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    low = 0.0 if k == 0 else max(0.0, centre - half)     # biên đúng bằng 0/1, tránh sai số làm tròn
    high = 1.0 if k == n else min(1.0, centre + half)
    return Proportion(k, n, p, low, high)


@dataclass
class McNemar:
    a_only: int      # A đúng/có, B không
    b_only: int      # B đúng/có, A không
    p_value: float   # hai phía, exact (nhị thức)


def mcnemar_exact(a: list[bool], b: list[bool]) -> McNemar:
    """McNemar exact: chỉ các cặp LỆCH nhau mang thông tin; dưới H0 số lệch theo chiều A ~
    Binomial(b+c, 0,5). Cần >= 6 cặp lệch cùng chiều mới có thể p < 0,05."""
    if len(a) != len(b):
        raise ValueError("hai dãy phải cùng độ dài (bắt cặp theo cạnh)")
    a_only = sum(1 for x, y in zip(a, b) if x and not y)
    b_only = sum(1 for x, y in zip(a, b) if y and not x)
    n = a_only + b_only
    if n == 0:
        return McNemar(0, 0, 1.0)
    tail = sum(math.comb(n, i) for i in range(min(a_only, b_only) + 1)) / 2 ** n
    return McNemar(a_only, b_only, min(1.0, 2 * tail))


# ---------------------------------------------------------------- kết cục từng cạnh
@dataclass
class EdgeOutcome:
    trial_id: str
    pair_key: str
    label: str
    archetype: str
    reached: dict[str, bool] = field(default_factory=dict)
    allowed: dict[str, bool] = field(default_factory=dict)


def _sets(results: list[DependencyEdgeResult], keep_all: bool) -> tuple[set, set]:
    if keep_all:
        reached = {r.identity_key.pair_key() for r in results}
        allowed = {r.identity_key.pair_key() for r in results if _is_suggested_allow(r)}
    else:
        reached = predicted_positive_pairs(results)
        allowed = set(reached)
    return {"|".join(k) for k in reached}, {"|".join(k) for k in allowed}


def evaluate_trial(loaded: LoadedTrial, config: ScoringConfig = EXPERIMENT_CONFIG,
                   selector_validator=None) -> tuple[list[EdgeOutcome], dict]:
    t = loaded.trial
    runs = {
        "tier1": (run_tier1(t.traffic_series, t.config_evidence, t.trial_id, config=config,
                            selector_validator=selector_validator), True),
        "b1": (run_baseline_b1(t.traffic_series, t.config_evidence, t.trial_id, config=config), False),
        "b2": (run_baseline_b2(t.traffic_series, t.config_evidence, t.trial_id, config=config), False),
    }
    sets = {m: _sets(res, keep_all) for m, (res, keep_all) in runs.items()}
    outcomes = []
    for pk, meta in sorted(loaded.labels.items()):
        o = EdgeOutcome(t.trial_id, pk, meta["label"], meta.get("archetype", ""))
        for m, (reached, allowed) in sets.items():
            o.reached[m] = pk in reached
            o.allowed[m] = pk in allowed
        outcomes.append(o)
    extra = {m: {"review_size": len(reached - allowed),
                 "unlabeled": sorted(reached - set(loaded.labels))} for m, (reached, allowed) in sets.items()}
    return outcomes, extra


# ---------------------------------------------------------------- tổng hợp
def summarize(outcomes: list[EdgeOutcome], extras: dict[str, dict]) -> dict:
    dep = [o for o in outcomes if o.label == "DEP"]
    none = [o for o in outcomes if o.label == "NONE"]
    nondep = [o for o in outcomes if o.label == "ALLOW_NONDEP"]
    report: dict = {"n_edges": {"DEP": len(dep), "NONE": len(none), "ALLOW_NONDEP": len(nondep)}, "methods": {}}
    for m in METHODS:
        report["methods"][m] = {
            "dep_reached": asdict(wilson(sum(o.reached[m] for o in dep), len(dep))),
            "dep_missed": sum(not o.reached[m] for o in dep),
            "dep_auto_allowed": asdict(wilson(sum(o.allowed[m] for o in dep), len(dep))),
            "none_allow_fp": asdict(wilson(sum(o.allowed[m] for o in none), len(none))),
            "none_reached": sum(o.reached[m] for o in none),
            "nondep_allowed": asdict(wilson(sum(o.allowed[m] for o in nondep), len(nondep))),
            "review_size_total": sum(e[m]["review_size"] for e in extras.values()),
            "unlabeled": {tid: e[m]["unlabeled"] for tid, e in extras.items() if e[m]["unlabeled"]},
        }
    report["mcnemar"] = {}
    for base in ("b1", "b2"):
        report["mcnemar"][f"tier1_vs_{base}"] = {
            "dep_reached": asdict(mcnemar_exact([o.reached["tier1"] for o in dep], [o.reached[base] for o in dep])),
            "none_allowed": asdict(mcnemar_exact([o.allowed["tier1"] for o in none],
                                                 [o.allowed[base] for o in none])),
        }
    by_arch: dict[str, dict] = {}
    for o in outcomes:
        row = by_arch.setdefault(o.archetype, {"label": o.label, "n": 0,
                                               **{f"{m}_reached": 0 for m in METHODS},
                                               **{f"{m}_allowed": 0 for m in METHODS}})
        row["n"] += 1
        for m in METHODS:
            row[f"{m}_reached"] += o.reached[m]
            row[f"{m}_allowed"] += o.allowed[m]
    report["by_archetype"] = dict(sorted(by_arch.items()))
    return report


def evaluate_dir(trial_dir: str | Path, **kwargs) -> dict:
    outcomes, extras = [], {}
    paths = sorted(Path(trial_dir).glob("trial-*.json"))
    for p in paths:
        loaded = load_trial(p)
        if not loaded.labels:
            raise ValueError(f"{p.name} không có ground_truth_labels — đây là dữ liệu đợt cũ?")
        o, e = evaluate_trial(loaded, **kwargs)
        outcomes += o
        extras[loaded.trial.trial_id] = e
    report = summarize(outcomes, extras)
    report["trials"] = [p.stem for p in paths]
    report["edges"] = [asdict(o) for o in outcomes]
    return report


def format_markdown(report: dict) -> str:
    def pct(p: dict) -> str:
        return f"{p['k']}/{p['n']} = {p['rate']:.0%} [{p['low']:.0%}–{p['high']:.0%}]"

    lines = ["| Phương pháp | DEP tới tay admin | DEP tự cho phép | NONE tự cho phép (FP) | Admin phải duyệt |",
             "|---|---|---|---|---|"]
    for m in METHODS:
        r = report["methods"][m]
        lines.append(f"| {m} | {pct(r['dep_reached'])} | {pct(r['dep_auto_allowed'])} | "
                     f"{pct(r['none_allow_fp'])} | {r['review_size_total']} |")
    lines += ["", "| Loại cạnh | Nhãn | n | " + " | ".join(f"{m} tới/cho phép" for m in METHODS) + " |",
              "|---|---|---|" + "---|" * len(METHODS)]
    for arch, row in report["by_archetype"].items():
        cells = " | ".join(f"{row[f'{m}_reached']}/{row[f'{m}_allowed']}" for m in METHODS)
        lines.append(f"| {arch} | {row['label']} | {row['n']} | {cells} |")
    lines.append("")
    for name, res in report["mcnemar"].items():
        d, n = res["dep_reached"], res["none_allowed"]
        lines.append(f"- McNemar {name}: DEP tới tay admin {d['a_only']} vs {d['b_only']} (p={d['p_value']:.3g}); "
                     f"NONE tự cho phép {n['a_only']} vs {n['b_only']} (p={n['p_value']:.3g})")
    unl = report["methods"]["tier1"]["unlabeled"]
    if unl:
        lines.append(f"- Cặp chưa có nhãn cần gán tay: {sum(len(v) for v in unl.values())} (xem report.json)")
    return "\n".join(lines) + "\n"


def main(argv: Optional[Iterable[str]] = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("trial_dir", help="thư mục trial-XX.json do 08_export --synth-manifest sinh")
    p.add_argument("--out", required=True, help="file report JSON")
    args = p.parse_args(list(argv) if argv is not None else None)
    report = evaluate_dir(args.trial_dir)
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(format_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
