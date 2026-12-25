"""Job Tầng 2 trên dashboard: kiểm tham số, dựng lệnh, migration CHECK của run_jobs."""
import sqlite3
from pathlib import Path

import pytest

from orchestration.api.jobs import JobError, build_command, validate_tier2_params
from orchestration.db import ensure_schema

REPO = Path(__file__).resolve().parents[2]
D2 = REPO / "infra" / "d2" / "build" / "d2"


def _base(**kw):
    p = {"dataset": "D2", "src": str(REPO / "tier2_agent"), "namespace": "d2", "mode": "scan"}
    p.update(kw)
    return p


def test_agent_mode_requires_token_cap():
    with pytest.raises(JobError, match="trần"):
        validate_tier2_params(_base(mode="agent"))
    p = validate_tier2_params(_base(mode="agent", max_total_input_tokens="700000"))
    assert p["max_total_input_tokens"] == 700000


def test_rejects_unknown_mode_missing_path_and_no_key_field():
    with pytest.raises(JobError):
        validate_tier2_params(_base(mode="xyz"))
    with pytest.raises(JobError, match="không thấy"):
        validate_tier2_params(_base(src="khong/co/thu/muc"))
    with pytest.raises(JobError, match="cần dataset"):
        validate_tier2_params({"src": "tier2_agent", "namespace": "d2", "mode": "scan"})


def test_relative_paths_resolve_from_repo_and_manifests_split():
    p = validate_tier2_params(_base(src="tier2_agent", manifests="tier2_agent orchestration"))
    assert p["src"] == str((REPO / "tier2_agent").resolve())
    assert len(p["manifests"]) == 2


def test_command_has_no_api_key_and_scan_mode():
    p = validate_tier2_params(_base())
    cmd = build_command("tier2", db_path=Path("/x.db"), settings={}, run_id=None, params=p,
                        out_dir=Path("/o"), python="py")
    assert cmd[:3] == ["py", "-m", "orchestration.cli_tier2_job"]
    assert "--mode" in cmd and cmd[cmd.index("--mode") + 1] == "scan"
    assert not any("KEY" in c.upper() for c in cmd)


def test_old_run_jobs_check_is_migrated_and_rows_kept(tmp_path):
    db = tmp_path / "old.sqlite3"
    from orchestration.db import OPERATIONS_SCHEMA
    body = OPERATIONS_SCHEMA.split("CREATE TABLE IF NOT EXISTS run_jobs (", 1)[1].split(");", 1)[0]
    old = body.replace("'export', 'tier2'", "'export'")
    assert old != body
    conn = sqlite3.connect(db)
    conn.execute(f"CREATE TABLE run_jobs ({old})")
    conn.execute("INSERT INTO run_jobs (job_id,event,kind,params,requested_by,at) "
                 "VALUES ('j1','QUEUED','batch','{}','bin','t')")
    conn.commit()
    ensure_schema(conn)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='run_jobs'").fetchone()[0]
    assert "'tier2'" in sql
    assert conn.execute("SELECT job_id FROM run_jobs").fetchall() == [("j1",)]
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE run_jobs SET message='x'")


@pytest.mark.skipif(not (D2 / "src").exists(), reason="chưa sinh D2 (infra/d2/gen_d2.py)")
def test_scan_job_end_to_end(tmp_path):
    from orchestration import cli_tier2_job
    from orchestration.db import open_db
    db = tmp_path / "k.sqlite3"
    open_db(db).close()
    rc = cli_tier2_job.main(["--db", str(db), "--out", str(tmp_path / "out"), "--dataset", "D2s",
                             "--src", str(D2 / "src"), "--manifests", str(D2 / "manifests.yaml"),
                             "--namespace", "d2", "--mode", "scan"])
    assert rc == 0
    keys = [r[0] for r in open_db(db).execute("SELECT run_key FROM tier2_runs ORDER BY run_key")]
    assert keys == ["D2s/-/B0/rep0", "D2s/-/B1/rep0"]
