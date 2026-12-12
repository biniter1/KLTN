"""Giai đoạn 2 (10/12): cấu hình theo phiên bản, snapshot tải lên, job runner (chạy/huỷ/dừng/dừng ngay)."""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from orchestration.api.app import ApiSettings, create_app
from orchestration.api.jobs import JobRunner, build_command
from orchestration.api.settings import DEFAULTS
from orchestration.db import connect, open_db
from orchestration.replay import replay_trial_file
from orchestration.run_log import StopRequested

from .test_api import FakePRSource

REPO = Path(__file__).resolve().parents[2]
REAL_TRIAL = REPO / "infra" / "trial_data" / "trial-01.json"
SLEEPER = "import time\nfrom orchestration.run_log import install_stop_handler\ninstall_stop_handler()\ntime.sleep(60)\n"


def fake_builder(kind, *, db_path, settings, run_id, params, out_dir, python=sys.executable):
    """replay chạy THẬT; batch = tiến trình ngủ (để thử dừng); export = chép file export thật ra out_dir."""
    if kind == "replay":
        return build_command(kind, db_path=db_path, settings=settings, run_id=run_id, params=params,
                             out_dir=out_dir, python=python)
    if kind == "export":
        code = (f"import shutil, pathlib; p = pathlib.Path({str(out_dir)!r}); p.mkdir(parents=True, exist_ok=True); "
                f"shutil.copy({str(REAL_TRIAL)!r}, p / 'trial-01.json'); (p / 'broken.json').write_text('{{}}')")
        return [python, "-c", code]
    return [python, "-c", SLEEPER]


@pytest.fixture
def app_settings(tmp_path):
    return ApiSettings(db_path=tmp_path / "ops.sqlite3", data_dir=tmp_path / "data", pr_source=FakePRSource(),
                       job_command_builder=fake_builder)


@pytest.fixture
def live(app_settings):
    with TestClient(create_app(app_settings)) as c:      # `with` -> lifespan -> job runner chạy
        yield c


def wait_job(client, job_id, states=("EXITED", "KILLED", "CANCELLED_BEFORE_START", "LOST"), timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/jobs/{job_id}").json()
        if job["state"] in states:
            return job
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} không tới {states}: {client.get(f'/jobs/{job_id}').json()}")


def save_settings(client, **over):
    r = client.post("/settings", json={"settings": {**over}, "saved_by": "bin"})
    assert r.status_code == 201, r.text
    return r.json()["version"]


# ---------------------------------------------------------------- cấu hình
def test_settings_are_versioned_and_validated(app_settings):
    client = TestClient(create_app(app_settings))
    assert client.get("/settings").json()["current"] is None
    for bad in ({"nope": 1}, {"prometheus_url": "localhost:9090"}, {"window_days": 0},
                {"skip_tier2": False}, {"namespace": "Bad_NS"}, {"end_time": "hôm qua"}):
        assert client.post("/settings", json={"settings": bad, "saved_by": "bin"}).status_code == 422, bad
    v1 = save_settings(client)
    v2 = save_settings(client, window_days=3, prometheus_url="http://10.0.0.5:9090")
    body = client.get("/settings").json()
    assert (v1, v2) == (1, 2) and body["current"]["version"] == 2 and body["current"]["settings"]["window_days"] == 3
    assert [h["version"] for h in body["history"]] == [2, 1] and body["history"][1]["settings"] == DEFAULTS
    conn = connect(app_settings.db_path)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE orchestration_settings SET saved_by = 'x'")


def test_check_prometheus_reports_unreachable(app_settings):
    client = TestClient(create_app(app_settings))
    r = client.get("/settings/check-prometheus", params={"url": "http://127.0.0.1:9"}).json()
    assert r["ok"] is False and r["error"]


def test_build_command_maps_only_real_flags():
    s = {**DEFAULTS, "skip_tier2": False, "source_root": "/src", "stateful": True, "end_time": "2026-12-17T23:59:59Z"}
    cmd = build_command("batch", db_path=Path("x.db"), settings=s, run_id="trial-03", params={}, out_dir=Path("o"))
    assert cmd[1:3] == ["-m", "orchestration.cli_batch"] and "--skip-tier2" not in cmd
    assert cmd[cmd.index("--source-root") + 1] == "/src" and "--stateful" in cmd and "--image-config" not in cmd
    assert cmd[cmd.index("--end-time") + 1] == "2026-12-17T23:59:59Z"
    exp = build_command("export", db_path=Path("x.db"), settings=DEFAULTS, run_id=None, params={}, out_dir=Path("o"))
    assert exp[1].endswith("08_export_trial_data.py") and "--synth-manifest" in exp and exp[exp.index("--out-dir") + 1] == "o"
    from orchestration.cli_batch import build_parser
    build_parser().parse_args(cmd[3:])          # mọi cờ sinh ra đều là cờ cli_batch nhận thật


# ---------------------------------------------------------------- snapshot
def test_snapshot_upload_validates_and_dedups(app_settings):
    client = TestClient(create_app(app_settings))
    content = json.loads(REAL_TRIAL.read_text())
    r = client.post("/snapshots", json={"content": content, "uploaded_by": "bin", "filename": "trial-01.json"})
    assert r.status_code == 201 and r.json()["origin"] == "USER_UPLOADED" and r.json()["trial_id"] == "trial-01"
    assert r.json()["series_count"] == len(content["traffic_series"]) and Path(r.json()["file_path"]).exists()
    again = client.post("/snapshots", json={"content": REAL_TRIAL.read_text(), "uploaded_by": "bin"}).json()
    assert again["duplicate"] is True and again["snapshot_id"] == r.json()["snapshot_id"]
    for bad, msg in (({"trial_id": "x"}, "thiếu"), ({**content, "trial_id": "../etc"}, "trial_id"),
                     ({**content, "traffic_series": [{"count": 1}]}, "traffic_series[0]"), ("không phải json", "JSON")):
        res = client.post("/snapshots", json={"content": bad, "uploaded_by": "bin"})
        assert res.status_code == 422 and msg in res.json()["detail"], (bad, res.text)
    assert len(client.get("/snapshots").json()) == 1
    assert client.get(f"/snapshots/{r.json()['snapshot_id']}/file").json()["trial_id"] == "trial-01"


# ---------------------------------------------------------------- job runner
def test_replay_job_runs_real_tier1_from_snapshot(live):
    snap = live.post("/snapshots", json={"content": json.loads(REAL_TRIAL.read_text()), "uploaded_by": "bin"}).json()
    ids = live.post("/jobs", json={"kind": "replay", "snapshot_ids": [snap["snapshot_id"]], "requested_by": "bin"}).json()["job_ids"]
    job = wait_job(live, ids[0])
    assert job["exit_code"] == 0 and job["result"] == "SUCCESS" and job["run_id"] == "trial-01"
    runs = live.get("/pipeline-runs", params={"run_id": "trial-01"}).json()
    assert runs[-1]["status"] == "SUCCESS" and runs[-1]["steps"]["tier1"]["status"] == "SUCCESS"
    assert "SUCCESS" in live.get(f"/jobs/{ids[0]}/log").text
    assert live.get("/overview").json()["jobs"] == {"queued": 0, "running": 0}


def test_jobs_need_settings_and_valid_targets(live):
    assert live.post("/jobs", json={"kind": "batch", "run_ids": ["trial-01"], "requested_by": "bin"}).status_code == 422
    assert live.post("/jobs", json={"kind": "replay", "snapshot_ids": ["snap_nope"], "requested_by": "bin"}).status_code == 422
    assert live.post("/jobs", json={"kind": "rm -rf", "requested_by": "bin"}).status_code == 422


def test_stop_kill_and_cancel(live):
    save_settings(live)
    a, b = live.post("/jobs", json={"kind": "batch", "run_ids": ["trial-01", "trial-02"], "requested_by": "bin"}).json()["job_ids"]
    wait_job(live, a, states=("RUNNING",))
    assert live.post(f"/jobs/{a}/cancel", json={"requested_by": "bin"}).status_code == 409   # đang chạy -> phải Dừng
    assert live.post(f"/jobs/{b}/cancel", json={"requested_by": "bin", "reason": "đổi ý"}).json()["result"] == "CANCELLED_BEFORE_START"
    assert live.post(f"/jobs/{a}/stop", json={"requested_by": "bin"}).status_code == 200
    stopped = wait_job(live, a)
    assert stopped["state"] == "EXITED" and stopped["result"] == "STOPPED" and stopped["exit_code"] != 0
    assert wait_job(live, b)["state"] == "CANCELLED_BEFORE_START" and wait_job(live, b)["started_at"] is None
    c = live.post("/jobs", json={"kind": "batch", "run_ids": ["trial-03"], "requested_by": "bin"}).json()["job_ids"][0]
    wait_job(live, c, states=("RUNNING",))
    live.post(f"/jobs/{c}/kill", json={"requested_by": "bin", "reason": "treo"})
    killed = wait_job(live, c)
    assert killed["state"] == "KILLED" and [x["action"] for x in killed["controls"]] == ["kill"]
    assert live.post(f"/jobs/{c}/stop", json={"requested_by": "bin"}).status_code == 409   # đã kết thúc


def test_export_job_registers_valid_snapshots_only(live):
    save_settings(live)
    job_id = live.post("/jobs", json={"kind": "export", "requested_by": "bin"}).json()["job_ids"][0]
    job = wait_job(live, job_id)
    assert job["exit_code"] == 0 and "đăng ký 1 snapshot" in job["message"] and "broken.json" in job["message"]
    snaps = live.get("/snapshots").json()
    assert [(s["origin"], s["trial_id"], s["job_id"]) for s in snaps] == [("SYSTEM_CAPTURED", "trial-01", job_id)]


def test_running_job_from_dead_server_becomes_lost(app_settings):
    from orchestration.api import ops_store

    conn = open_db(app_settings.db_path)
    ops_store.insert_job_event(conn, job_id="job_old", event="RUNNING", kind="batch", run_id="trial-01", params={},
                               requested_by="bin", pid=999999)
    conn.close()
    runner = JobRunner(app_settings.db_path, app_settings.data_dir, command_builder=fake_builder)
    runner.start()
    runner.shutdown()
    client = TestClient(create_app(app_settings))
    assert client.get("/jobs/job_old").json()["state"] == "LOST"


def test_stop_signal_marks_attempt_failed_not_official(tmp_path, monkeypatch):
    import tier1.pipeline as pipeline

    def boom(*a, **k):
        raise StopRequested("dừng theo yêu cầu của người vận hành (SIGTERM)")

    monkeypatch.setattr(pipeline, "run_tier1", boom)
    db = tmp_path / "s.sqlite3"
    out = replay_trial_file(db, REAL_TRIAL)
    assert out.status == "FAILED" and out.stopped
    conn = connect(db)
    step = conn.execute("SELECT * FROM pipeline_step_status WHERE step = 'tier1'").fetchone()
    assert step["status"] == "FAILED" and json.loads(step["detail"])["stopped"] is True
    assert conn.execute("SELECT COUNT(*) FROM dependency_current_state").fetchone()[0] == 0
