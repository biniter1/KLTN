"""Ghi 4 bảng điều khiển vận hành — nơi DUY NHẤT có câu ghi vào orchestration_settings, run_jobs,
run_control, data_snapshots (tests/test_write_boundaries.py). Mọi bảng append-only."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Optional


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def insert_settings(conn: sqlite3.Connection, settings: dict, saved_by: str, note: Optional[str] = None) -> int:
    cur = conn.execute("INSERT INTO orchestration_settings (settings, saved_by, note, saved_at) VALUES (?, ?, ?, ?)",
                       (json.dumps(settings, ensure_ascii=False), saved_by, note, _now()))
    return int(cur.lastrowid)


def insert_job_event(conn: sqlite3.Connection, *, job_id: str, event: str, kind: str, run_id: Optional[str],
                     params: dict, requested_by: str, settings_version: Optional[int] = None,
                     pid: Optional[int] = None, exit_code: Optional[int] = None, message: Optional[str] = None) -> None:
    conn.execute(
        "INSERT INTO run_jobs (job_id, event, kind, run_id, params, settings_version, pid, exit_code, requested_by, "
        "message, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (job_id, event, kind, run_id, json.dumps(params, ensure_ascii=False), settings_version, pid, exit_code,
         requested_by, message, _now()))


def insert_control(conn: sqlite3.Connection, job_id: str, action: str, requested_by: str,
                   reason: Optional[str] = None) -> None:
    conn.execute("INSERT INTO run_control (job_id, action, requested_by, reason, at) VALUES (?, ?, ?, ?, ?)",
                 (job_id, action, requested_by, reason, _now()))


def insert_snapshot(conn: sqlite3.Connection, rec: dict) -> dict:
    rec = {**rec, "created_at": rec.get("created_at") or _now()}
    cols = ("snapshot_id", "origin", "trial_id", "file_path", "sha256", "size_bytes", "series_count", "config_count",
            "labelled_pairs", "export_format", "created_by", "note", "job_id", "created_at")
    conn.execute(f"INSERT OR IGNORE INTO data_snapshots ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                 [rec.get(c) for c in cols])
    return rec
