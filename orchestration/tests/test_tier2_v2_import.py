"""Tầng 2 v2 trong orchestration (26/12): nạp kết quả lần chạy, chỉ thêm, API chỉ đọc."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from orchestration.api.app import ApiSettings, create_app
from orchestration.db import open_db
from orchestration.tier2_store import import_run_dir

from .test_api import FakePRSource

REPO = Path(__file__).resolve().parents[2]


def _cand(src, dst, grp, origin, qid=None, site="svc:a.py:3"):
    v = {"source": origin, "question_id": qid, "destination": ["ns", dst, 8080, "HTTP"], "site_ids": [site],
         "static_dead": False, **{k: {"status": "PASS", "detail": k} for k in ("E1", "E2", "E3", "E4")}}
    return {"source": src, "source_namespace": "ns", "destination": dst, "destination_namespace": "ns", "port": 8080,
            "protocol": "HTTP", "origins": [origin], "tier1_status": None, "traffic_seen": None,
            "decision": {"group": grp, "reasons": [f"E1..E4 {grp}"], "flags": []}, "never_observed": False,
            "note": "", "verifications": [v]}


@pytest.fixture()
def run_dir(tmp_path):
    d = tmp_path / "all"
    d.mkdir()
    (d / "questions.json").write_text(json.dumps([
        {"question_id": "q:svc:lib/f.py:8", "service": "svc", "namespace": "ns", "kind": "UNRESOLVED_SITE",
         "site_id": "svc:lib/f.py:8", "file": "lib/f.py", "line": 8, "hint": "tham số `url`", "prompt": "..."}]))
    result = {"config": "B4", "groups": {"R": 2, "Q": 0, "X": 0}, "questions": [], "open_questions": [],
              "coverage": [{"service": "svc", "blind": True, "reasons": ["dynamic_import_or_dispatch"],
                            "details": ["p.py:11 importlib.import_module"], "recommendation": "chỉ ghi log"}],
              "candidates": [_cand("svc", "media", "R", "agent", qid="q:svc:lib/f.py:8", site="svc:lib/f.py:8"),
                             _cand("svc", "db", "R", "static", site="svc:a.py:3")]}
    (d / "result_B4_rep1.json").write_text(json.dumps(result))
    (d / "result_B1_rep1.json").write_text(json.dumps({**result, "config": "B1", "groups": {"R": 1, "Q": 0, "X": 0},
                                                      "candidates": result["candidates"][1:]}))
    ev = {"question_id": "q:svc:lib/f.py:8", "verdict": "CALLS", "destination": {"service": "media", "port": 8080},
          "chain": [{"file": "lib/f.py", "line": 8, "quote": "requests.get(url)"}], "address_trace": []}
    (d / "answers_rep1.jsonl").write_text(
        json.dumps({"question_id": "q:svc:lib/f.py:8", "stop_reason": "model_error", "evidences": [], "tool_calls": []}) + "\n" +
        json.dumps({"question_id": "q:svc:lib/f.py:8", "stop_reason": "submitted", "evidences": [ev], "input_tokens": 1000,
                    "output_tokens": 50, "tool_calls": [{"name": "read_file", "input": {"path": "lib/f.py"}, "output": "x" * 2000}]}) + "\n")
    return d


def test_import_writes_runs_evidence_and_sites(tmp_path, run_dir):
    conn = open_db(tmp_path / "t.db")
    out = import_run_dir(conn, run_dir, dataset="D2", model="m")
    assert sorted(out.imported) == ["D2/-/B1/rep1", "D2/-/B4/rep1"]
    b4 = conn.execute("SELECT * FROM tier2_runs WHERE run_key='D2/-/B4/rep1'").fetchone()
    assert b4["model"] == "m" and b4["input_tokens"] == 1000          # bản ghi chạy tiếp thắng bản ghi lỗi
    b1 = conn.execute("SELECT * FROM tier2_runs WHERE run_key='D2/-/B1/rep1'").fetchone()
    assert b1["model"] is None and b1["input_tokens"] == 0             # C1 không dùng LLM
    sites = {r["site_id"]: r for r in conn.execute("SELECT * FROM tier2_call_sites WHERE run_key='D2/-/B4/rep1'")}
    assert sites["svc:lib/f.py:8"]["status"] == "UNRESOLVED" and sites["svc:lib/f.py:8"]["stop_reason"] == "submitted"
    assert sites["svc:a.py:3"]["status"] == "RESOLVED" and sites["svc:p.py:11"]["status"] == "OPAQUE"
    trace = json.loads(sites["svc:lib/f.py:8"]["tool_trace"])
    assert len(trace[0]["output"]) < 700                               # kết quả công cụ được rút gọn
    assert import_run_dir(conn, run_dir, dataset="D2").skipped        # không nạp đè


def test_tier2_tables_are_append_only(tmp_path, run_dir):
    conn = open_db(tmp_path / "t.db")
    import_run_dir(conn, run_dir, dataset="D2")
    for sql in ("UPDATE tier2_evidence SET grp='X'", "DELETE FROM tier2_runs", "DELETE FROM tier2_call_sites"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)


def test_api_reads_tier2(tmp_path, run_dir):
    db = tmp_path / "t.db"
    import_run_dir(open_db(db), run_dir, dataset="D1", trial_id="trial-01")
    client = TestClient(create_app(ApiSettings(db_path=db, pr_source=FakePRSource(), enable_jobs=False)))
    runs = client.get("/tier2/runs", params={"trial_id": "trial-01"}).json()
    assert {r["config"] for r in runs} == {"B1", "B4"}
    run = client.get("/tier2/run", params={"run_key": "D1/trial-01/B4/rep1"}).json()
    assert [e["grp"] for e in run["evidence"]] == ["R", "R"] and run["coverage"][0]["blind"]
    agent_site = next(c for c in run["call_sites"] if c["status"] == "UNRESOLVED")
    assert agent_site["evidences"][0]["destination"]["service"] == "media"
    edge = client.get("/tier2/edge", params={"trial_id": "trial-01", "source": "svc", "destination": "media"}).json()
    assert edge and edge[0]["config"] == "B4"
    assert client.get("/tier2/run", params={"run_key": "nope"}).status_code == 404


def test_real_d2_confirmation_run_matches_report(tmp_path):
    d2 = REPO / "results" / "tier2_v2" / "d2_confirm" / "all"
    if not d2.exists():
        pytest.skip("không có kết quả D2")
    conn = open_db(tmp_path / "t.db")
    import_run_dir(conn, d2, dataset="D2", model="gpt-4.1-2025-04-14")
    counts = dict(conn.execute("SELECT grp, COUNT(*) FROM tier2_evidence WHERE run_key='D2/-/B4/rep1' GROUP BY grp").fetchall())
    assert counts == {"R": 63, "Q": 26}                                 # khớp KET_QUA_D2.md, lần xác nhận
    run = conn.execute("SELECT input_tokens FROM tier2_runs WHERE run_key='D2/-/B4/rep1'").fetchone()
    assert run["input_tokens"] == 634445
