"""Nạp kết quả Tầng 1 từ file trial (định dạng `08_export`) thành `Tier1Candidate` cho pipeline v2.

Chạy lại `tier1.pipeline.run_tier1` (không ghi DB, cấu hình EXPERIMENT_CONFIG) trên traffic +
config evidence trong file, giống `orchestration/replay.py`. Import tier1 trễ: package tier2 vẫn
dùng được khi không có tier1. Đường dẫn tier1 lấy từ KLTN_TIER1_PATH hoặc thư mục anh em
`tier1_inference/` của repo.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..v2.nav_tools import TrafficLookup
from ..v2.pipeline import Tier1Candidate


def _ensure_tier1_path() -> None:
    try:
        import tier1  # noqa: F401
        return
    except ImportError:
        pass
    cand = os.environ.get("KLTN_TIER1_PATH") or str(Path(__file__).resolve().parents[3] / "tier1_inference")
    if cand not in sys.path:
        sys.path.insert(0, cand)


@dataclass
class TrialTier1:
    trial_id: str
    candidates: list[Tier1Candidate]
    traffic: "SeriesTraffic"
    status_counts: dict[str, int]


class SeriesTraffic(TrafficLookup):
    """Tra traffic từ series trong file trial. `available_days` = độ dài cửa sổ export."""

    def __init__(self, series: list, window_days: int) -> None:
        self.window_days = window_days
        self._by_pair: dict[tuple[str, str], list] = {}
        for s in series:
            if s.protocol == "DNS":
                continue
            self._by_pair.setdefault((s.source_canonical_service, s.destination_canonical_service), []).append(s)

    def lookup(self, source: str, destination: str, days: int) -> Optional[dict]:
        rows = self._by_pair.get((source, destination))
        if not rows:
            return None
        return {"count": sum(r.count for r in rows), "distinct_days": max(r.distinct_days for r in rows),
                "available_days": self.window_days}


def load_trial_tier1(path: str | Path, window_days: int = 7) -> TrialTier1:
    _ensure_tier1_path()
    from tier1.config import EXPERIMENT_CONFIG
    from tier1.pipeline import run_tier1
    from tier1.trial_io import load_trial

    loaded = load_trial(path)
    trial = loaded.trial
    results = run_tier1(trial.traffic_series, trial.config_evidence, snapshot_id=f"v2-{trial.trial_id}",
                        conn=None, config=EXPERIMENT_CONFIG)
    cands, counts = [], {}
    for r in results:
        status = r.dependency_status.value
        counts[status] = counts.get(status, 0) + 1
        if r.dns_auto_allow:
            continue
        k = r.identity_key
        cands.append(Tier1Candidate(
            source=k.source_canonical_service, source_namespace=k.source_namespace,
            destination=k.destination_canonical_service, destination_namespace=k.destination_namespace,
            port=k.port, protocol=(k.protocol or "").upper(), status=status,
            traffic_seen=(r.count or 0) > 0, has_config=r.config_finding is not None))
    return TrialTier1(trial.trial_id, cands, SeriesTraffic(trial.traffic_series, window_days), counts)
