"""Dashboard (10/12): route đọc mới, bảng traffic_series, replay từ file export, giao diện tĩnh."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from orchestration.api.app import ApiSettings, create_app
from orchestration.db import connect_readonly
from orchestration.replay import replay_trial_file

from .test_api import FakePRSource, client, make_client, seeded_trial  # noqa: F401  (dùng lại fixture)

REPO = Path(__file__).resolve().parents[2]
REAL_TRIAL = REPO / "infra" / "trial_data" / "trial-01.json"


def test_ui_is_served_and_root_redirects(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/ui/"
    page = client.get("/ui/")
    assert page.status_code == 200 and "app.js" in page.text and 'lang="vi"' in page.text
    for asset in ("app.js", "api.js", "charts.js", "graph.js", "styles.css", "fonts.css"):
        assert client.get(f"/ui/{asset}").status_code == 200


def test_overview_counts_match_review_queue(seeded_trial, client):
    ov = client.get("/overview").json()
    assert [t["run_id"] for t in ov["trials"]] == ["trial-01"]
    trial = ov["trials"][0]
    assert trial["official_attempt_id"] == seeded_trial.attempt_id
    assert sum(trial["dependency_status_counts"].values()) == len(client.get("/dependencies").json())
    assert ov["review"]["total"] == len(client.get("/review-queue").json()) > 0
    assert ov["running"] == []


def test_batch_writes_traffic_series_with_daily_counts(seeded_trial, client):
    data = client.get("/traffic-series", params={"run_id": "trial-01"}).json()
    assert data["attempt_id"] == seeded_trial.attempt_id
    kept = data["series"]
    assert kept and all(s["kept_for_trial"] == 1 and s["data_source"] == "live" for s in kept)
    assert any(isinstance(s["daily_counts"], dict) and s["daily_counts"] for s in kept)
    everything = client.get("/traffic-series", params={"run_id": "trial-01", "include_dropped": True}).json()["series"]
    dropped = [s for s in everything if not s["kept_for_trial"]]
    # cạnh STRONG của trial-02 nằm cùng namespace -> bị loại khỏi trial-01 nhưng vẫn lưu để truy vết
    assert any(s["source_canonical_service"] == "shippingservice" and s["destination_canonical_service"] == "emailservice"
               for s in dropped)
    one = kept[0]
    only = client.get("/traffic-series", params={"attempt_id": one["attempt_id"], "identity_key": one["identity_key"]}).json()
    assert {s["identity_key"] for s in only["series"]} == {one["identity_key"]}
    assert client.get("/traffic-series").status_code == 400


def test_config_trace_links_edge_to_raw_items(seeded_trial, client):
    deps = client.get("/dependencies").json()
    dep = next(d for d in deps if d["config_finding"] in ("FOUND_STRUCTURAL", "FOUND_EMBEDDED"))
    trace = client.get(f"/config-trace/{dep['id']}").json()
    assert trace["dependency"]["id"] == dep["id"]
    ev = trace["config_evidence"][0]
    ref_ids = {r["item_id"] for r in ev["evidence_refs"]}
    assert ref_ids and {i["item_id"] for i in ev["raw_items"]} == ref_ids
    assert client.get("/config-trace/999999").status_code == 404
    items = client.get("/config-items", params={"attempt_id": dep["attempt_id"]}).json()
    extractions = client.get("/config-extractions", params={"attempt_id": dep["attempt_id"]}).json()
    assert items and extractions


def test_agent_sessions_list(seeded_trial, client, infra_files):
    from tier2_agent.models import SessionState
    from tier2_agent.storage import Storage

    dep = client.get("/dependencies").json()[0]
    storage = Storage(str(infra_files["db_path"]))
    sid = f"{seeded_trial.attempt_id}#demo"
    storage.create_session(SessionState(run_id=sid, edge_identity_key=dep["identity_key"], session_started_at=time.time()))
    storage.close()
    mine = next(s for s in client.get("/agent-sessions").json() if s["run_id"] == sid)
    assert mine["rounds"] == 0 and mine["tool_calls"] == 0 and mine["phase"] == "RUNNING"
    assert any(s["run_id"] == sid for s in client.get("/agent-sessions", params={"run_id": "trial-01"}).json())
    assert client.get("/agent-sessions", params={"run_id": "trial-99"}).json() == []


def test_replay_real_export_file(tmp_path):
    """Chạy lại Tầng 1 trên file export THẬT của đợt 1 — không cần cụm."""
    db = tmp_path / "replay.sqlite3"
    out = replay_trial_file(db, REAL_TRIAL)
    assert out.status == "SUCCESS" and out.attempt_id == "trial-01.a1" and sum(out.tier1_status_counts.values()) > 0
    raw = json.loads(REAL_TRIAL.read_text())
    conn = connect_readonly(db)
    try:
        steps = {r["step"]: r for r in conn.execute("SELECT * FROM pipeline_step_status WHERE attempt_id = 'trial-01.a1'")}
        assert all(steps[s]["status"] == "SUCCESS" for s in ("trial", "traffic_collector", "config_collector", "tier1", "tier2"))
        assert json.loads(steps["tier2"]["detail"])["skipped"] is True
        assert json.loads(steps["trial"]["detail"])["data_source"] == "snapshot_file"
        n = conn.execute("SELECT COUNT(*) FROM traffic_series WHERE attempt_id = 'trial-01.a1'").fetchone()[0]
        assert n == len(raw["traffic_series"])
        assert conn.execute("SELECT COUNT(*) FROM dependency_current_state").fetchone()[0] == sum(out.tier1_status_counts.values())
    finally:
        conn.close()
    assert replay_trial_file(db, REAL_TRIAL).attempt_id == "trial-01.a2"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_ui_screens_render_without_js_errors(tmp_path):
    """Mở mọi màn hình bằng Chromium thật trên DB nạp từ file export; lỗi JS -> fail.
    Bỏ qua nếu máy không có Playwright/Chromium."""
    sync_api = pytest.importorskip("playwright.sync_api")
    import uvicorn

    db = tmp_path / "ui.sqlite3"
    replay_trial_file(db, REAL_TRIAL)
    d2 = REPO / "results" / "tier2_v2" / "d2_confirm" / "all"
    if d2.exists():
        from orchestration.db import open_db
        from orchestration.tier2_store import import_run_dir
        import_run_dir(open_db(db), d2, dataset="D2", model="gpt-4.1-2025-04-14")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(ApiSettings(db_path=db, pr_source=FakePRSource(), enable_jobs=False)),
                                           host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        if server.started:
            break
        time.sleep(0.1)
    try:
        with sync_api.sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception as exc:  # noqa: BLE001
                pytest.skip(f"không chạy được Chromium: {exc}")
            page = browser.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/fonts.googleapis.com/**", lambda r: r.abort())
            for route in ("overview", "tier1?run=trial-01", "traffic?run=trial-01", "config?run=trial-01", "tier2", "tier2old",
                          "review", "alerts", "exceptions", "exceptions/new", "changes", "blocked", "gatekeeper",
                          "run", "jobs", "snapshots", "settings"):
                page.goto(f"http://127.0.0.1:{port}/ui/#/{route}")
                page.wait_for_selector("h1", timeout=5000)
                assert page.locator("h1").inner_text() != "Lỗi", route
            page.goto(f"http://127.0.0.1:{port}/ui/#/tier1?run=trial-01")
            page.click("tr[data-edge]")
            page.wait_for_selector(".drawer h3", timeout=5000)
            if d2.exists():                                                # Tầng 2 v2: bảng + 2 ngăn kéo
                page.goto(f"http://127.0.0.1:{port}/ui/#/tier2")
                page.click("tr[data-t2edge]")
                page.wait_for_selector(".drawer h3", timeout=5000)
                page.goto(f"http://127.0.0.1:{port}/ui/#/tier2?grp=Q")
                page.click("tr[data-t2site]")
                page.wait_for_selector(".drawer h2", timeout=5000)
            page.goto(f"http://127.0.0.1:{port}/ui/#/overview?run=trial-01")
            page.wait_for_selector(".map g.e", timeout=5000)
            assert page.locator(".map g.e").count() > 5                     # bản đồ vẽ đủ cạnh
            page.locator(".map g.e").first.dispatch_event("click")
            page.wait_for_selector(".drawer h3", timeout=5000)
            browser.close()
            assert not errors, errors
    finally:
        server.should_exit = True
        thread.join(timeout=5)
