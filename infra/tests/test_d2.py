"""Bộ D2 (TIER2_AGENT_V2.md mục 9.3): bộ sinh và nhãn lấy bằng chạy thật."""

from __future__ import annotations

import json
import py_compile
import sys
from pathlib import Path

import pytest

D2 = Path(__file__).resolve().parent.parent / "d2"
sys.path.insert(0, str(D2))

import exec_oracle  # noqa: E402
import gen_d2  # noqa: E402


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("d2")
    gen_d2.generate(out, seed=20261212, n=6)
    gt = exec_oracle.build_ground_truth(out)
    return out, gt


def test_generator_is_deterministic(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    gen_d2.generate(a, 5, 3)
    gen_d2.generate(b, 5, 3)
    fa = {p.relative_to(a): p.read_text() for p in a.rglob("*") if p.is_file()}
    fb = {p.relative_to(b): p.read_text() for p in b.rglob("*") if p.is_file()}
    assert fa == fb


def test_all_generated_code_compiles(built):
    out, _ = built
    for p in (out / "src").rglob("*.py"):
        py_compile.compile(str(p), doraise=True)


def test_oracle_labels_match_design_and_run_cleanly(built):
    out, gt = built
    design = json.loads((out / "design.json").read_text())["services"]
    n_design = sum(len(v) for v in design.values())
    assert len(gt["edges"]) == n_design
    assert all(not r["errors"] for r in gt["run_report"].values())
    labels = {e["label"] for e in gt["edges"]}
    assert labels == {"DEP", "NONE"}
    dep_sites = [e for e in gt["edges"] if e["label"] == "DEP"]
    assert all(e["sites"] and ":" in e["sites"][0] for e in dep_sites)


def test_quarter_end_edge_needs_quarter_end_date(built, monkeypatch):
    out, gt = built
    qe = [e for e in gt["edges"] if e["pattern"] == "quarter_end"]
    if not qe:
        pytest.skip("seed này không sinh quarter_end")
    monkeypatch.setattr(exec_oracle, "DATES", ["2026-03-17"])
    svc = qe[0]["source"]
    docs = list(__import__("yaml").safe_load_all((out / "manifests.yaml").read_text()))
    res = exec_oracle.run_service(out / "src" / svc, exec_oracle.env_of(docs, svc))
    hit = {exec_oracle.parse_event(ev, "d2")[0] for ev in res["events"]}
    assert qe[0]["destination"] not in hit


def test_oracle_independent_of_tier2():
    text = (D2 / "exec_oracle.py").read_text()
    assert "tier2_agent" not in text.replace("KHÔNG dùng code của tier2", "")


@pytest.mark.parametrize("ev,expected", [
    ({"kind": "HTTP", "address": "http://pay.d2.svc.cluster.local:8080/x"}, ("pay", 8080, "HTTP")),
    ({"kind": "HTTP", "address": "http://pay/x"}, ("pay", 80, "HTTP")),
    ({"kind": "GRPC", "address": "tax:50051"}, ("tax", 50051, "GRPC")),
    ({"kind": "POSTGRES", "address": "host=orders-db port=5432 dbname=app"}, ("orders-db", 5432, "TCP")),
    ({"kind": "REDIS", "host": "kv-cache", "port": 6379}, ("kv-cache", 6379, "TCP")),
    ({"kind": "SOCKET", "host": "metrics.d2", "port": 9125}, ("metrics", 9125, "TCP")),
])
def test_parse_event(ev, expected):
    assert exec_oracle.parse_event(ev, "d2") == expected
