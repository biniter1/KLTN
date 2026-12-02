"""13_tier2_rq2.py — chạy offline trên service cấy THẬT do codegen sinh + trial JSON dạng export.
Labeler giả lập là "oracle" (CALL nếu đoạn nằm ngoài legacy/) — kiểm ĐƯỜNG ỐNG, không phải năng lực LLM."""

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INFRA / "synthetic"))
spec = importlib.util.spec_from_file_location("rq2", INFRA / "scripts" / "13_tier2_rq2.py")
rq2 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rq2)

import codegen  # noqa: E402
from synth_pool import generate_trials  # noqa: E402
from tier2_agent.llm.labeling import ScriptedLabeler  # noqa: E402

NS = "shared-eval"


def _oracle(payload, ids):
    out = []
    for block in payload.split("<snippet ")[1:]:
        sid = block.split('"')[1]
        path = block.split('file="')[1].split('"')[0]
        body = block.split(">", 1)[1].split("</snippet>")[0]
        line = next(ln.split(": ", 1)[1] for ln in body.strip().splitlines()
                    if ": " in ln and ln.split(": ", 1)[1].strip())
        out.append({"id": sid, "label": "MENTION" if path.startswith("legacy/") else "CALL", "quote": line,
                    "reason": "oracle"})
    return {"labels": out}


def _export_like(trial):
    series, config = [], []
    for e in trial.edges:
        if e.expected_requests():
            series.append({"source_namespace": NS, "source_canonical_service": e.source, "destination_namespace": NS,
                           "destination_canonical_service": e.destination, "protocol": e.protocol,
                           "count": e.expected_requests(), "traffic_days": e.active_dates})
        if e.in_config:
            config.append({"source_namespace": NS, "source_canonical_service": e.source, "destination_namespace": NS,
                           "destination_canonical_service": e.destination, "config_finding": "FOUND_STRUCTURAL",
                           "evidence_refs": [{"source_kind": "env", "key": e.env_var}]})
    labels = {e.pair_key(): {"label": e.label.value, "archetype": e.archetype.value} for e in trial.edges}
    return {"trial_id": trial.trial_id, "traffic_series": series, "config_evidence": config,
            "ground_truth_labels": labels}


def test_rq2_pipeline_offline(tmp_path):
    trials = generate_trials(3, window_start=date(2026, 12, 8))
    codegen.generate(trials, tmp_path / "build")
    td = tmp_path / "td"
    td.mkdir()
    for t in trials:
        (td / f"{t.trial_id}.json").write_text(json.dumps(_export_like(t)))
    labeler = ScriptedLabeler(fn=_oracle)
    rows = rq2.run(td, tmp_path / "build" / "src", labeler, runs=2, repeat_sample=4)
    first = [r for r in rows if r["run"] == 0]
    assert len(first) == 3 * 6                       # A3×2, A4, A5, A6, A7 mỗi trial
    by = {}
    for r in first:
        by.setdefault(r["archetype"], set()).add(r["final_status"])
    assert by == {"A3_SPARSE": {"CONFIDENT"}, "A4_DORMANT_CONFIG": {"CONFIDENT"},
                  "A5_DORMANT_CODE": {"NEEDS_MONITORING"}, "A6_STALE": {"INSUFFICIENT_BASIS"},
                  "A7_SPURIOUS": {"INSUFFICIENT_BASIS"}}
    s = rq2.summarize(rows)
    assert s["dep_confident"]["k"] == 9 and s["dep_confident"]["n"] == 12 and s["none_confident_fp"]["k"] == 0
    assert s["stability"] == {"edges_repeated": 4, "edges_changed": 0}
    assert len(rows) == 18 + 4 and s["llm_calls"] == len(rows)
