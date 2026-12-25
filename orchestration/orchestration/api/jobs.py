"""Job runner (DASHBOARD_DESIGN.md mục 2b — "dashboard thay CLI"): chạy trong API Server, mỗi lúc
ĐÚNG 1 job, mỗi job là 1 TIẾN TRÌNH RIÊNG (Batch vẫn là bên duy nhất ghi bảng của nó; API chỉ
ghi run_jobs/run_control/data_snapshots qua ops_store).

    batch    python -m orchestration.cli_batch ...    (Prometheus thật)
    replay   python -m orchestration.cli_replay ...   (từ 1 snapshot)
    export   python infra/scripts/08_export_trial_data.py --shared --all ...  -> mỗi file ra = 1
             snapshot SYSTEM_CAPTURED
    tier2    python -m orchestration.cli_tier2_job ...  (quét mã + tác nhân, rồi nạp kết quả; khoá
             API lấy từ biến môi trường của API Server, không bao giờ nằm trong params)

Dừng (SIGTERM): tiến trình con bắt tín hiệu, ghi bước đang chạy + trial = FAILED "dừng theo yêu
cầu" (run_log.StopRequested) -> attempt dở không bao giờ vào kết quả chính thức. Dừng ngay
(SIGKILL): không kịp ghi gì; job ghi KILLED, attempt bị bỏ lại ở RUNNING và dashboard đánh dấu
"bị ngắt" (readers.overview). API Server khởi động lại giữa chừng -> job đang chạy ghi LOST.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

from ..db import connect
from . import ops_store
from .snapshots import SnapshotValidationError, store_snapshot_file, validate_trial_bytes

ORCH_DIR = Path(__file__).resolve().parents[2]          # <repo>/orchestration
REPO = ORCH_DIR.parent
TERMINAL = {"EXITED", "KILLED", "CANCELLED_BEFORE_START", "LOST"}
KINDS = ("batch", "replay", "export", "tier2")
TIER2_MODES = ("scan", "agent")


class JobError(ValueError):
    pass


def _flag(args: list, name: str, value) -> None:
    if value is not None and value != "":
        args += [name, str(value)]


def build_command(kind: str, *, db_path: Path, settings: dict, run_id: Optional[str], params: dict,
                  out_dir: Path, python: str = sys.executable) -> list[str]:
    s = settings
    if kind == "replay":
        return [python, "-m", "orchestration.cli_replay", "--db", str(db_path), params["file_path"]]
    if kind == "batch":
        args = [python, "-m", "orchestration.cli_batch", "--run-id", run_id, "--db", str(db_path),
                "--namespace", s["namespace"], "--prometheus-url", s["prometheus_url"],
                "--window-days", str(s["window_days"]), "--ground-truth-dir", s["ground_truth_dir"]]
        _flag(args, "--metrics-backend", s.get("metrics_backend"))
        _flag(args, "--logs-url", s.get("logs_url"))
        _flag(args, "--owner-map", s.get("owner_map"))
        _flag(args, "--kubeconfig", s.get("kubeconfig"))
        _flag(args, "--end-time", s.get("end_time"))
        if s.get("skip_tier2"):
            args.append("--skip-tier2")
        else:
            _flag(args, "--source-root", s.get("source_root"))
            _flag(args, "--api-server", s.get("api_server"))
        for key, flag in (("stateful", "--stateful"), ("fail_on_scrape_gap", "--fail-on-scrape-gap"),
                          ("image_config", "--image-config"), ("allow_short_window", "--allow-short-window")):
            if s.get(key):
                args.append(flag)
        return args
    if kind == "export":
        args = [python, str(REPO / "infra" / "scripts" / "08_export_trial_data.py"), "--shared", "--all",
                "--shared-namespace", s["namespace"], "--prometheus-url", s["prometheus_url"],
                "--window-days", str(s["window_days"]), "--ground-truth-dir", s["ground_truth_dir"],
                "--out-dir", str(out_dir)]
        _flag(args, "--metrics-backend", s.get("metrics_backend"))
        _flag(args, "--logs-url", s.get("logs_url"))
        _flag(args, "--synth-manifest", s.get("synth_manifest"))
        _flag(args, "--owner-map", s.get("owner_map"))
        _flag(args, "--kubeconfig", s.get("kubeconfig"))
        _flag(args, "--end-time", s.get("end_time"))
        return args
    if kind == "tier2":
        args = [python, "-m", "orchestration.cli_tier2_job", "--db", str(db_path), "--out", str(out_dir),
                "--dataset", params["dataset"], "--src", params["src"], "--namespace", params["namespace"],
                "--layout", params.get("layout", "flat"), "--mode", params["mode"]]
        if params.get("manifests"):
            args += ["--manifests", *params["manifests"]]
        _flag(args, "--trial-dir", params.get("trial_dir"))
        _flag(args, "--max-total-input-tokens", params.get("max_total_input_tokens"))
        _flag(args, "--repeat", params.get("repeat"))
        return args
    raise JobError(f"kind không hợp lệ: {kind}")


def validate_tier2_params(params: dict) -> dict:
    p = {k: v for k, v in (params or {}).items() if v not in (None, "", [])}
    for key in ("dataset", "src", "namespace", "mode"):
        if not p.get(key):
            raise JobError(f"job Tầng 2 cần {key}")
    if p["mode"] not in TIER2_MODES:
        raise JobError("mode phải là scan (không gọi LLM) hoặc agent")
    if p.get("layout", "flat") not in ("flat", "trial"):
        raise JobError("layout phải là flat hoặc trial")
    if isinstance(p.get("manifests"), str):
        p["manifests"] = p["manifests"].split()
    if p["mode"] == "agent":
        cap = int(p.get("max_total_input_tokens") or 0)
        if cap <= 0:
            raise JobError("chạy tác nhân phải đặt trần tổng token đầu vào (giữ tiền)")
        p["max_total_input_tokens"] = cap
    if "repeat" in p:
        p["repeat"] = max(1, min(5, int(p["repeat"])))
    def _abs(val: str) -> str:               # đường dẫn tương đối tính từ gốc repo
        path = Path(val) if Path(val).is_absolute() else REPO / val
        if not path.exists():
            raise JobError(f"không thấy đường dẫn {val}")
        return str(path.resolve())
    p["src"] = _abs(p["src"])
    if p.get("trial_dir"):
        p["trial_dir"] = _abs(p["trial_dir"])
    p["manifests"] = [_abs(m) for m in p.get("manifests", [])]
    return p


class JobRunner:
    def __init__(self, db_path: Path, data_dir: Path, *, python: str = sys.executable,
                 command_builder: Callable[..., list[str]] = build_command, poll_seconds: float = 0.3):
        self.db_path = Path(db_path)
        self.data_dir = Path(data_dir)
        self.python = python
        self.command_builder = command_builder
        self.poll = poll_seconds
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop_thread = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._current: Optional[dict] = None          # job đang chạy: {"job_id", "proc", "killed"}

    # ------------------------------------------------------------------ vòng đời
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._mark_lost()
        self._stop_thread.clear()
        self._thread = threading.Thread(target=self._loop, name="kltn-job-runner", daemon=True)
        self._thread.start()

    def shutdown(self, timeout: float = 5.0) -> None:
        self._stop_thread.set()
        self._wake.set()
        with self._lock:
            cur = self._current
        if cur and cur["proc"].poll() is None:
            self._signal(cur["proc"], signal.SIGTERM)
        if self._thread:
            self._thread.join(timeout)

    def _conn(self):
        return connect(self.db_path)

    def _mark_lost(self) -> None:
        """Job RUNNING của lần API Server trước không còn ai theo dõi -> LOST (không đoán kết quả)."""
        conn = self._conn()
        try:
            for job in _latest_events(conn):
                if job["event"] == "RUNNING":
                    ops_store.insert_job_event(conn, job_id=job["job_id"], event="LOST", kind=job["kind"],
                                               run_id=job["run_id"], params=json.loads(job["params"]),
                                               requested_by="system", pid=job["pid"],
                                               message="API Server khởi động lại khi job đang chạy")
        finally:
            conn.close()

    # ------------------------------------------------------------------ thao tác của người
    def submit(self, kind: str, *, requested_by: str, run_id: Optional[str] = None,
               params: Optional[dict] = None, settings_version: Optional[int] = None) -> str:
        if kind not in KINDS:
            raise JobError(f"kind phải là 1 trong {KINDS}")
        params = dict(params or {})
        if kind == "batch" and not run_id:
            raise JobError("job batch cần run_id (trial)")
        if kind == "replay" and not params.get("file_path"):
            raise JobError("job replay cần snapshot")
        if kind == "tier2":
            params = validate_tier2_params(params)
        if kind in ("batch", "export") and settings_version is None:
            raise JobError("chưa có cấu hình — lưu cấu hình trước khi chạy với Prometheus")
        job_id = f"job_{time.strftime('%m%d%H%M%S')}_{uuid.uuid4().hex[:4]}"
        conn = self._conn()
        try:
            ops_store.insert_job_event(conn, job_id=job_id, event="QUEUED", kind=kind, run_id=run_id, params=params,
                                       requested_by=requested_by, settings_version=settings_version)
        finally:
            conn.close()
        self._wake.set()
        return job_id

    def control(self, job_id: str, action: str, requested_by: str, reason: Optional[str] = None) -> str:
        conn = self._conn()
        try:
            job = _job_state(conn, job_id)
            if job is None:
                raise KeyError(job_id)
            state = job["event"]
            if state in TERMINAL:
                raise JobError(f"job đã kết thúc ({state})")
            if action == "cancel" and state != "QUEUED":
                raise JobError("chỉ huỷ được job đang chờ; job đang chạy thì dùng Dừng")
            if action in ("stop", "kill") and state != "RUNNING":
                raise JobError("job chưa chạy — dùng Huỷ")
            ops_store.insert_control(conn, job_id, action, requested_by, reason)
            if action == "cancel":
                ops_store.insert_job_event(conn, job_id=job_id, event="CANCELLED_BEFORE_START", kind=job["kind"],
                                           run_id=job["run_id"], params=json.loads(job["params"]),
                                           requested_by=requested_by, message=reason)
                return "CANCELLED_BEFORE_START"
        finally:
            conn.close()
        with self._lock:
            cur = self._current
        if not cur or cur["job_id"] != job_id or cur["proc"].poll() is not None:
            raise JobError("job không còn chạy")
        if action == "kill":
            cur["killed"] = True
            self._signal(cur["proc"], signal.SIGKILL)
        else:
            cur["stopped"] = True
            self._signal(cur["proc"], signal.SIGTERM)
        return "SIGNALLED"

    @staticmethod
    def _signal(proc: subprocess.Popen, sig) -> None:
        try:
            os.killpg(proc.pid, sig)                    # cả nhóm tiến trình (start_new_session)
        except (ProcessLookupError, PermissionError):
            try:
                proc.send_signal(sig)
            except ProcessLookupError:
                pass

    # ------------------------------------------------------------------ vòng chạy
    def _loop(self) -> None:
        while not self._stop_thread.is_set():
            job = None
            conn = self._conn()
            try:
                queued = [j for j in _latest_events(conn) if j["event"] == "QUEUED"]
                job = queued[0] if queued else None
            finally:
                conn.close()
            if job is None:
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            self._run(job)

    def _run(self, job: dict) -> None:
        job_id, kind, run_id = job["job_id"], job["kind"], job["run_id"]
        params = json.loads(job["params"])
        work = self.data_dir / "jobs" / job_id
        work.mkdir(parents=True, exist_ok=True)
        conn = self._conn()
        try:
            settings = _settings_version(conn, job["settings_version"]) if job["settings_version"] else {}
            try:
                cmd = self.command_builder(kind, db_path=self.db_path, settings=settings, run_id=run_id,
                                           params=params, out_dir=work / "out", python=self.python)
            except Exception as exc:  # noqa: BLE001
                ops_store.insert_job_event(conn, job_id=job_id, event="EXITED", kind=kind, run_id=run_id,
                                           params=params, requested_by="system", exit_code=-1,
                                           message=f"không dựng được lệnh: {exc}")
                return
            log = open(work / "output.log", "wb")
            log.write((" ".join(cmd) + "\n\n").encode())
            log.flush()
            env = dict(os.environ, PYTHONUNBUFFERED="1")
            proc = subprocess.Popen(cmd, cwd=str(ORCH_DIR), stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True, env=env)
            with self._lock:
                self._current = {"job_id": job_id, "proc": proc, "killed": False, "stopped": False}
            ops_store.insert_job_event(conn, job_id=job_id, event="RUNNING", kind=kind, run_id=run_id, params=params,
                                       requested_by="system", pid=proc.pid, settings_version=job["settings_version"],
                                       message=" ".join(cmd))
            while proc.poll() is None:
                time.sleep(self.poll)
            log.close()
            with self._lock:
                cur, self._current = self._current, None
            if cur["killed"]:
                ops_store.insert_job_event(conn, job_id=job_id, event="KILLED", kind=kind, run_id=run_id, params=params,
                                           requested_by="system", pid=proc.pid, exit_code=proc.returncode,
                                           message="dừng ngay (SIGKILL) — attempt đang chạy bị bỏ dở")
                return
            message = "dừng theo yêu cầu (SIGTERM)" if cur["stopped"] else None
            if kind == "export" and proc.returncode == 0:
                message = self._register_exports(conn, job_id, work / "out", job["requested_by"])
            ops_store.insert_job_event(conn, job_id=job_id, event="EXITED", kind=kind, run_id=run_id, params=params,
                                       requested_by="system", pid=proc.pid, exit_code=proc.returncode, message=message)
        finally:
            conn.close()

    def _register_exports(self, conn, job_id: str, out_dir: Path, requested_by: str) -> str:
        ok, bad = [], []
        for path in sorted(out_dir.glob("*.json")):
            raw = path.read_bytes()
            try:
                summary = validate_trial_bytes(raw)
            except SnapshotValidationError as exc:
                bad.append(f"{path.name}: {exc}")
                continue
            snap_id, stored, digest = store_snapshot_file(raw, self.data_dir)
            ops_store.insert_snapshot(conn, {**summary, "snapshot_id": snap_id, "origin": "SYSTEM_CAPTURED",
                                             "file_path": str(stored), "sha256": digest, "size_bytes": len(raw),
                                             "created_by": requested_by, "job_id": job_id,
                                             "note": f"export bởi {job_id}"})
            ok.append(snap_id)
        return f"đăng ký {len(ok)} snapshot" + (f"; bỏ {len(bad)} file lỗi: {'; '.join(bad)}" if bad else "")


# ---------------------------------------------------------------------- đọc (dùng chung với readers)
def _latest_events(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT r.* FROM run_jobs r WHERE r.id = (SELECT MAX(id) FROM run_jobs q WHERE q.job_id = r.job_id) "
        "ORDER BY r.id").fetchall()
    return [dict(r) for r in rows]


def _job_state(conn, job_id: str) -> Optional[dict]:
    row = conn.execute("SELECT * FROM run_jobs WHERE job_id = ? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
    return dict(row) if row else None


def _settings_version(conn, version: int) -> dict:
    row = conn.execute("SELECT settings FROM orchestration_settings WHERE version = ?", (version,)).fetchone()
    return json.loads(row[0]) if row else {}
