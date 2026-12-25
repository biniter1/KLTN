"""ORCHESTRATION_DESIGN.md mục 3: "UI/API Server KHÔNG có câu lệnh nào đụng tới bảng này
trong codebase của nó — không phải 'được quyền nhưng không dùng', mà là khả năng đó không
tồn tại trong code." Test này QUÉT MÃ NGUỒN để khoá luật đó lại, không chỉ kiểm hành vi."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
ORCH = ROOT / "orchestration" / "orchestration"
API = ORCH / "api"

_WRITE_RE = re.compile(r"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE|DELETE\s+FROM|ALTER\s+TABLE|DROP\s+TABLE)\s+(\w+)")

BATCH_OWNED = {"dependency_evidence", "pipeline_run_log", "collection_quality_log", "config_raw_items",
               "config_extractions", "config_evidence", "llm_extraction_cache", "agent_rounds", "trace_log", "llm_usage",
               "traffic_series"}
API_OWNED = {"human_decisions", "agent_tool_call_log", "emergency_exceptions"}
OPS_OWNED = {"orchestration_settings", "run_jobs", "run_control", "data_snapshots"}
CONTINUITY_OWNED = {"config_change_log", "blocked_connection_log"}
TIER2_OWNED = {"tier2_runs", "tier2_evidence", "tier2_call_sites"}
POLICY_OWNED = {"policy_impact_reports"}


def _source(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if path.name == "db.py":
        # migration CHECK của human_decisions (chép nguyên dữ liệu sang bảng dựng lại) là ngoại lệ
        # DUY NHẤT, được kiểm riêng ở test_db_migration_is_the_only_db_write
        for fn in ("def _migrate_human_decisions_check", "def _migrate_run_jobs_check"):
            start = text.index(fn)
            end = text.index("\ndef ", start + 1)
            text = text[:start] + text[end:]
    return text


def _written_tables(path: Path) -> set[str]:
    return set(_WRITE_RE.findall(_source(path)))


def _py_files(*dirs: Path) -> list[Path]:
    return [p for d in dirs for p in d.rglob("*.py") if "__pycache__" not in p.parts]


@pytest.mark.parametrize("path", _py_files(API), ids=lambda p: p.name)
def test_api_server_never_writes_batch_tables(path):
    assert not (_written_tables(path) & BATCH_OWNED), f"{path.name} ghi vào bảng của Batch Orchestrator"


def test_only_decisions_store_writes_human_decisions():
    writers = {p.name for p in _py_files(ROOT / "orchestration", ROOT / "tier1_inference" / "tier1",
                                         ROOT / "tier2_agent" / "tier2_agent")
               if "tests" not in p.parts and "human_decisions" in _written_tables(p)}
    assert writers == {"decisions_store.py"}


def test_only_gatekeeper_writes_tool_call_log():
    writers = {p.name for p in _py_files(ROOT / "orchestration") if "tests" not in p.parts
               and "agent_tool_call_log" in _written_tables(p)}
    assert writers == {"gatekeeper.py"}


@pytest.mark.parametrize("path", [p for p in _py_files(ORCH) if p.parent == ORCH], ids=lambda p: p.name)
def test_batch_side_never_writes_api_tables(path):
    assert not (_written_tables(path) & (API_OWNED | OPS_OWNED))


def test_only_ops_store_writes_operations_tables():
    for table in OPS_OWNED:
        writers = {p.relative_to(ORCH).as_posix() for p in _py_files(ROOT / "orchestration", ROOT / "tier1_inference" / "tier1")
                   if "tests" not in p.parts and table in _written_tables(p)}
        assert writers == {"api/ops_store.py"}, table


def test_api_does_not_import_batch_writers():
    for path in _py_files(API):
        text = path.read_text(encoding="utf-8")
        for forbidden in ("insert_results", "insert_quality_log", "insert_config_evidence", "apply_tier2_result",
                          "from ..batch", "PipelineRunLog"):
            assert forbidden not in text, f"{path.name} import/gọi {forbidden}"


def test_db_migration_is_the_only_db_write():
    text = (ORCH / "db.py").read_text(encoding="utf-8")
    body = text[text.index("def _migrate_human_decisions_check"):]
    body = body[:body.index("\ndef ")]
    assert set(_WRITE_RE.findall(body)) == {"human_decisions", "human_decisions_pre_migration"}
    body = text[text.index("def _migrate_run_jobs_check"):]
    body = body[:body.index("\ndef ")]
    assert set(_WRITE_RE.findall(body)) == {"run_jobs", "run_jobs_pre_migration"}  # chỉ dựng lại CHECK, chép nguyên
    assert not (_written_tables(ORCH / "db.py") & (API_OWNED | CONTINUITY_OWNED | BATCH_OWNED | OPS_OWNED))


def test_only_exceptions_store_writes_emergency_exceptions():
    writers = {p.name for p in _py_files(ROOT / "orchestration") if "tests" not in p.parts
               and "emergency_exceptions" in _written_tables(p)}
    assert writers == {"exceptions_store.py"}


def test_only_continuity_store_writes_its_logs():
    for table in CONTINUITY_OWNED:
        writers = {p.relative_to(ORCH).as_posix() for p in _py_files(ROOT / "orchestration")
                   if "tests" not in p.parts and table in _written_tables(p)}
        assert writers == {"continuity/store.py"}, table


@pytest.mark.parametrize("path", _py_files(API), ids=lambda p: p.name)
def test_api_server_never_writes_continuity_logs(path):
    assert not (_written_tables(path) & CONTINUITY_OWNED)


def test_only_traffic_store_writes_traffic_series():
    writers = {p.name for p in _py_files(ROOT / "orchestration", ROOT / "tier1_inference" / "tier1")
               if "tests" not in p.parts and "traffic_series" in _written_tables(p)}
    assert writers == {"traffic_store.py"}


def test_web_ui_has_no_direct_db_access():
    """Giao diện chỉ gọi API — không có file nào trong web/ nhắc tới SQL ghi."""
    for path in [p for ext in ("*.js", "*.html", "*.css") for p in (ORCH / "web").glob(ext)]:
        assert not _WRITE_RE.search(path.read_text(encoding="utf-8")), path.name


def test_only_tier2_store_writes_tier2_v2_tables():
    for table in TIER2_OWNED:
        writers = {p.relative_to(ORCH).as_posix() for p in _py_files(ROOT / "orchestration", ROOT / "tier2_agent" / "tier2_agent")
                   if "tests" not in p.parts and table in _written_tables(p)}
        assert writers == {"tier2_store.py"}, table


@pytest.mark.parametrize("path", _py_files(API), ids=lambda p: p.name)
def test_api_server_never_writes_tier2_v2_tables(path):
    assert not (_written_tables(path) & TIER2_OWNED)


def test_only_policy_store_writes_policy_reports():
    for table in POLICY_OWNED:
        writers = {p.relative_to(ORCH).as_posix() for p in _py_files(ROOT / "orchestration", ROOT / "tier1_inference" / "tier1")
                   if "tests" not in p.parts and table in _written_tables(p)}
        assert writers == {"policy/store.py"}, table


@pytest.mark.parametrize("path", _py_files(ORCH / "policy"), ids=lambda p: p.name)
def test_policy_module_never_writes_inference_tables(path):
    assert not (_written_tables(path) & (BATCH_OWNED | API_OWNED | OPS_OWNED | CONTINUITY_OWNED | TIER2_OWNED))
