"""Ghi `traffic_series` (DASHBOARD_DESIGN.md mục 3.A, 7.3) — CHỈ phía Batch dùng module này.

Trước 10/12 series chỉ nằm trong bộ nhớ của Batch nên dashboard không có gì để vẽ bảng/biểu
đồ lưu lượng. Mỗi attempt ghi mọi series nó thấy, kể cả series bị loại khi tách trial.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Iterable, Optional

from .run_log import utc_now_iso


def insert_traffic_series(conn: sqlite3.Connection, run_id: str, attempt_id: str, series: list,
                          *, daily_counts: Optional[list[dict]] = None, kept: Optional[Iterable] = None,
                          data_source: str = "live") -> int:
    """`series`: list `tier1.schema.TrafficSeries`. `daily_counts`: cùng thứ tự với `series`.
    `kept`: tập `id()` của series được giữ cho trial (None = giữ hết)."""
    kept_ids = None if kept is None else {id(s) for s in kept}
    now = utc_now_iso()
    rows = []
    for i, s in enumerate(series):
        daily = (daily_counts[i] if daily_counts and i < len(daily_counts) else None) or None
        cls = getattr(s.traffic_class, "value", s.traffic_class)
        rows.append((
            run_id, attempt_id, s.identity_key().as_string(),
            s.source_namespace, s.source_canonical_service, s.source_service_account,
            s.destination_namespace, s.destination_canonical_service, s.destination_service_account,
            s.protocol, s.port, s.port_source, s.path, int(s.count), int(s.error_count or 0),
            int(s.distinct_days), s.last_seen_days_ago, cls, getattr(s, "evidence_source", None),
            json.dumps(list(s.flags or []), ensure_ascii=False),
            json.dumps(daily, ensure_ascii=False) if daily else None,
            1 if kept_ids is None or id(s) in kept_ids else 0,
            data_source, now,
        ))
    conn.executemany(
        "INSERT INTO traffic_series (run_id, attempt_id, identity_key, source_namespace, source_canonical_service, "
        "source_service_account, destination_namespace, destination_canonical_service, destination_service_account, "
        "protocol, port, port_source, path, count, error_count, distinct_days, last_seen_days_ago, traffic_class, "
        "evidence_source, flags, daily_counts, kept_for_trial, data_source, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    return len(rows)
