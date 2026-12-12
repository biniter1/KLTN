"""Đối chiếu kết quả pipeline với ground truth theo archetype (TIER2_AGENT_V2.md mục 9.2).

Chỉ đọc file ground truth của bộ D1 (`infra/ground_truth_synth/trial-*.json`). Cạnh của
pipeline khớp ground truth theo (nguồn, đích, giao thức); cạnh không có trong ground
truth được báo riêng là "ngoài GT" để gán tay, không bị bỏ qua.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from ..v2.pipeline import PipelineResult


def load_gt(gt_dir: str | Path, canonical=None) -> list[dict]:
    """`canonical(tên)` đổi tên workload sang tên Istio thấy (scraper N2 -> vmagent)."""
    out = []
    for f in sorted(Path(gt_dir).glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(data, list):
            for g in data:
                if canonical:
                    g = dict(g, source=canonical(g["source"]), destination=canonical(g["destination"]))
                out.append(g)
    return out


def match(result: PipelineResult, gt: list[dict]) -> tuple[dict[str, str], list]:
    """(edge_id -> nhóm R/Q/X hoặc MISSING, danh sách ứng viên ngoài GT)."""
    by_key = {(c.source, c.destination, c.protocol): c for c in result.candidates}
    groups = {}
    gt_keys = set()
    for g in gt:
        key = (g["source"], g["destination"], g["protocol"])
        gt_keys.add(key)
        c = by_key.get(key)
        groups[f'{g.get("trial_id", "")}/{g["edge_id"]}'] = c.decision.group if c else "MISSING"
    extra = [c for k, c in by_key.items() if k not in gt_keys]
    return groups, extra


def archetype_table(result: PipelineResult, gt: list[dict]) -> list[tuple]:
    groups, extra = match(result, gt)
    cnt = Counter()
    for g in gt:
        cnt[(g["archetype"], g["label"], groups[f'{g.get("trial_id", "")}/{g["edge_id"]}'])] += 1
    rows = [("archetype", "nhãn", "nhóm", "số cạnh")]
    rows += [(a, lab, grp, n) for (a, lab, grp), n in sorted(cnt.items())]
    rows.append(("ngoài GT", "-", "-", len(extra)))
    return rows
