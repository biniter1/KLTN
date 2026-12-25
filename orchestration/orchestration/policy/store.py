"""Nơi DUY NHẤT ghi `policy_impact_reports` (append-only)."""

from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import datetime, timezone
from typing import Optional


def insert_report(conn: sqlite3.Connection, *, requested_by: str, origin: str, run_id: Optional[str], ambient: bool,
                  inventory_source: str, inventory_digest: str, policy_yaml: str, report: dict,
                  now: Optional[datetime] = None) -> str:
    at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    report_id = f"pir_{at.strftime('%m%d%H%M%S')}_{secrets.token_hex(2)}"
    with conn:
        conn.execute(
            "INSERT INTO policy_impact_reports (report_id, created_at, requested_by, origin, run_id, ambient,"
            " inventory_source, inventory_digest, policy_yaml, verdict, counts, report)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (report_id, at.isoformat(), requested_by, origin, run_id, int(ambient), inventory_source, inventory_digest,
             policy_yaml, report["verdict"], json.dumps(report["counts"], ensure_ascii=False),
             json.dumps(report, ensure_ascii=False)))
    return report_id
