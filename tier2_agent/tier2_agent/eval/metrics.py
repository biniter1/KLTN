"""Chỉ số đánh giá Tầng 2 v2 (TIER2_AGENT_V2.md mục 9.2) và khoảng tin cậy bootstrap theo cụm.

Khớp cạnh theo cặp (nguồn, đích), như pair_key của Tầng 1. Nhãn: DEP / ALLOW_NONDEP / NONE.
Ứng viên không có trong ground truth được đếm riêng (`outside_gt`), không bị bỏ đi âm thầm.
"""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from ..v2.pipeline import PipelineResult

R, Q, X, MISSING = "R", "Q", "X", "MISSING"


@dataclass(frozen=True)
class GTEdge:
    source: str
    destination: str
    protocol: str
    label: str            # DEP / ALLOW_NONDEP / NONE
    group: str = ""       # archetype (D1) hoặc pattern (D2), để chia bảng
    cluster: str = ""     # đơn vị bootstrap: trial (D1) hoặc service (D2)

    @property
    def key(self) -> tuple:
        # theo cặp như pair_key của Tầng 1; giao thức chỉ để mô tả
        return (self.source, self.destination)


def assign(results: Iterable[PipelineResult], gt: list[GTEdge]) -> tuple[dict[tuple, str], list[tuple]]:
    """(key GT -> nhóm R/Q/X/MISSING, danh sách (key, nhóm) của ứng viên ngoài GT)."""
    groups: dict[tuple, str] = {}
    for res in results:
        for c in res.candidates:
            groups[(c.source, c.destination)] = c.decision.group
    gt_keys = {g.key for g in gt}
    outside = [(k, v) for k, v in groups.items() if k not in gt_keys]
    return {g.key: groups.get(g.key, MISSING) for g in gt}, outside


def _ratio(a: int, b: int) -> Optional[float]:
    return None if b == 0 else a / b


def compute(gt: list[GTEdge], groups: dict[tuple, str], outside: list[tuple], open_questions: int = 0) -> dict:
    dep = [g for g in gt if g.label == "DEP"]
    none = [g for g in gt if g.label == "NONE"]
    allow = [g for g in gt if g.label in ("DEP", "ALLOW_NONDEP")]
    g_of = lambda e: groups[e.key]  # noqa: E731
    r_all = [g for g in gt if g_of(g) == R]
    q_all = [g for g in gt if g_of(g) == Q]
    r_out = sum(1 for _, v in outside if v == R)
    q_out = sum(1 for _, v in outside if v == Q)
    return {
        "n_dep": len(dep), "n_none": len(none), "n_allow": len(allow),
        "candidate_recall": _ratio(sum(g_of(e) != MISSING for e in dep), len(dep)),
        "retained_recall": _ratio(sum(g_of(e) in (R, Q) for e in dep), len(dep)),
        "recall_R": _ratio(sum(g_of(e) == R for e in dep), len(dep)),
        "unsafe_exclusion_rate": _ratio(sum(g_of(e) == X for e in dep), len(dep)),
        "precision_R": _ratio(sum(e.label == "DEP" for e in r_all), len(r_all) + r_out),
        "precision_R_allow": _ratio(sum(e.label in ("DEP", "ALLOW_NONDEP") for e in r_all), len(r_all) + r_out),
        "none_in_R": sum(g_of(e) == R for e in none),
        "none_in_X": sum(g_of(e) == X for e in none),
        "allow_retained_recall": _ratio(sum(g_of(e) in (R, Q) for e in allow), len(allow)),
        "admin_workload_Q": len(q_all) + q_out,
        "open_questions": open_questions,
        "outside_gt": {"R": r_out, "Q": q_out, "X": sum(1 for _, v in outside if v == X)},
        "groups": dict(Counter(g_of(e) for e in gt)),
    }


def by_group(gt: list[GTEdge], groups: dict[tuple, str]) -> list[tuple]:
    cnt: dict[tuple, Counter] = defaultdict(Counter)
    for e in gt:
        cnt[(e.group, e.label)][groups[e.key]] += 1
    rows = []
    for (grp, label), c in sorted(cnt.items()):
        rows.append((grp, label, c.get(R, 0), c.get(Q, 0), c.get(X, 0), c.get(MISSING, 0)))
    return rows


def cluster_bootstrap(gt: list[GTEdge], groups: dict[tuple, str], metric: Callable[[dict], Optional[float]],
                      n: int = 2000, seed: int = 7, alpha: float = 0.05) -> Optional[tuple[float, float]]:
    """Khoảng tin cậy (1-alpha) của 1 chỉ số, lấy mẫu lại theo cụm (trial / service).

    Cạnh ngoài GT không tham gia bootstrap (không có cụm), nên chỉ dùng cho chỉ số tính trên GT.
    """
    clusters: dict[str, list[GTEdge]] = defaultdict(list)
    for e in gt:
        clusters[e.cluster].append(e)
    keys = sorted(clusters)
    if len(keys) < 2:
        return None
    rng = random.Random(seed)
    vals = []
    for _ in range(n):
        sample = [e for k in (rng.choice(keys) for _ in keys) for e in clusters[k]]
        v = metric(compute(sample, groups, []))
        if v is not None:
            vals.append(v)
    if not vals:
        return None
    vals.sort()
    lo = vals[int(alpha / 2 * len(vals))]
    hi = vals[min(len(vals) - 1, int((1 - alpha / 2) * len(vals)))]
    return lo, hi
