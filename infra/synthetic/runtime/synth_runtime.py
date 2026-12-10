"""
Runtime dùng chung cho mọi service cấy (nằm trong image ở /opt/synth-harness, NGOÀI thư mục
source mà Tầng 2 đọc).

Service cấy viết như 1 service bình thường: khai các job bằng `@job("<id>")` rồi gọi `serve()`.
Nhịp chạy của từng job KHÔNG nằm trong source mà ở file lịch của harness
(`$SYNTH_HARNESS_DIR/<trial>/<service>.json`, đóng trong image) — giống job scheduler thật
lấy cron từ ngoài. File lịch khóa theo mã mờ (c1, c2…), không chứa tên đích; riêng lưu lượng
"lạc" (A7) do harness tự gọi bằng client chung, đích nằm trong file lịch — file này không được
Config Collector (không phải ConfigMap/env) hay Tầng 2 (ngoài thư mục source) đọc.

Mọi giờ đều theo UTC. Lỗi gọi chỉ được đếm/in ra, không làm chết tiến trình.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

_JOBS: dict[str, tuple[Callable[[], None], str]] = {}
_STATS = {"ok": 0, "error": 0}
_LOCK = threading.Lock()
QUARTER_ENDS = ("03-31", "06-30", "09-30", "12-31")
# Khoảng cách giữa các request của 1 đợt lưu lượng lạc (A7). Prometheus scrape 15 s; nếu cả đợt
# gói trong 1 lần scrape thì series mới sinh ra đứng yên -> increase() = 0 -> cạnh vô hình
# (phát hiện trên VM 10/12). 20 s -> đợt 3–10 request trải qua >= 3 lần scrape.
BURST_GAP_SECONDS = 20


def job(job_id: str, schedule: str = "external") -> Callable:
    """Đăng ký 1 job. `schedule="quarterly"`: chạy 1 lần vào ngày cuối quý, 23:00 UTC."""

    def deco(fn: Callable[[], None]) -> Callable[[], None]:
        _JOBS[job_id] = (fn, schedule)
        return fn

    return deco


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _load_plan() -> dict:
    root = Path(os.environ.get("SYNTH_HARNESS_DIR", "/opt/synth-harness/plans"))
    path = root / os.environ.get("SYNTH_TRIAL", "") / f"{os.environ.get('SYNTH_SERVICE', '')}.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _call(fn: Callable[[], None]) -> None:
    try:
        fn()
        ok = True
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"[synth] lỗi gọi {getattr(fn, '__name__', fn)}: {exc}", flush=True)
    with _LOCK:
        _STATS["ok" if ok else "error"] += 1


def is_active(entry: dict, now: datetime) -> bool:
    """Job lịch ngoài chạy trong phút `now` không: ngày nằm trong `dates` và phút-trong-ngày
    < `minutes` (khung bắt đầu `start_minute`, mặc định 0)."""
    if now.date().isoformat() not in entry.get("dates", []):
        return False
    minute = now.hour * 60 + now.minute - entry.get("start_minute", 0)
    return 0 <= minute < entry.get("minutes", 0)


def _run_minute(fn: Callable[[], None], rpm: int) -> None:
    gap = 60.0 / max(rpm, 1)
    for _ in range(rpm):
        started = time.monotonic()
        _call(fn)
        time.sleep(max(0.0, gap - (time.monotonic() - started)))


def _job_loop(job_id: str, fn: Callable[[], None], schedule: str, plan: dict) -> None:
    entry = plan.get("jobs", {}).get(job_id, {})
    last_quarter_run: Optional[str] = None
    while True:
        now = _now()
        if schedule == "quarterly":
            today = now.date().isoformat()
            if now.strftime("%m-%d") in QUARTER_ENDS and now.hour == 23 and last_quarter_run != today:
                last_quarter_run = today
                _call(fn)
        elif is_active(entry, now):
            _run_minute(fn, int(entry.get("rpm", 1)))
            continue
        time.sleep(60 - now.second)


def _burst_loop(bursts: list[dict]) -> None:
    from synth_clients import call_spec

    done: set[int] = set()
    while True:
        now = _now()
        for i, b in enumerate(bursts):
            if i not in done and now.date().isoformat() == b["date"] and now.hour >= b.get("hour", 10):
                done.add(i)
                for _ in range(int(b["count"])):
                    _call(lambda: call_spec(b["call"]))
                    time.sleep(BURST_GAP_SECONDS)
        time.sleep(30)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/healthz"):
            body, ctype = b"ok", "text/plain"
        elif self.path.startswith("/metrics"):
            with _LOCK:
                body = (f"synth_calls_ok {_STATS['ok']}\nsynth_calls_error {_STATS['error']}\n").encode()
            ctype = "text/plain"
        else:
            body, ctype = json.dumps({"service": os.environ.get("SYNTH_SERVICE"), "path": self.path}).encode(), \
                "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # im lặng
        pass


def serve(port: int = 8080) -> None:
    """Khởi chạy mọi job đã đăng ký + HTTP server (/healthz, /metrics, /api/*). Chặn mãi."""
    plan = _load_plan()
    for job_id, (fn, schedule) in _JOBS.items():
        threading.Thread(target=_job_loop, args=(job_id, fn, schedule, plan), daemon=True).start()
    if plan.get("bursts"):
        threading.Thread(target=_burst_loop, args=(plan["bursts"],), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", port), _Handler).serve_forever()
