"""Tầng 2 phương án A (fixed_pipeline): từ khóa tất định, thu đoạn code, kiểm trích dẫn,
luật kết luận do code quyết."""

from __future__ import annotations

import json

import pytest

from tier2_agent.fixed_pipeline import (
    EdgeQuery, build_keywords, collect_snippets, conclude, run_fixed, apply_labels, results_to_jsonl,
)
from tier2_agent.llm.labeling import ScriptedLabeler, labeling_schema

NS = "shared-eval"


class Traffic:
    def __init__(self, count=0):
        self.count = count
        self.calls = []

    def fetch_extended_window(self, edge, window_days):
        self.calls.append((edge, window_days))
        return {"count": self.count, "distinct_days": 1 if self.count else 0}


@pytest.fixture
def repo(tmp_path):
    svc = tmp_path / "otter-api"
    (svc / "legacy").mkdir(parents=True)
    (svc / "gen").mkdir()
    (svc / "main.py").write_text(
        "import os\nimport requests\n\nBASE = os.environ['UPSTREAM_3_URL']\n\n\n"
        "def sync_orders():\n    resp = requests.get(f'{BASE}/api/v1/orders', timeout=5)\n    resp.raise_for_status()\n\n\n"
        "def pull_rates():\n    with grpc.insecure_channel('currencyservice.shared-eval:7000') as ch:\n"
        "        demo_pb2_grpc.CurrencyServiceStub(ch).GetSupportedCurrencies(demo_pb2.Empty(), timeout=5)\n")
    (svc / "legacy" / "old_adservice.py").write_text(
        '"""Old adservice integration. Deprecated — no longer imported."""\nTARGET = "adservice:9555"\n')
    (svc / "gen" / "demo_pb2_grpc.py").write_text("class CurrencyServiceStub: pass  # currencyservice\n")
    (svc / "README.md").write_text("# otter-api\n- `currencyservice` (GRPC)\n")
    return tmp_path


def edge(dest, **kw):
    return EdgeQuery(NS, "otter-api", NS, dest, **kw)


def label_all(mapping):
    """ScriptedLabeler: nhãn theo từ khóa có trong đoạn, trích dòng đầu chứa từ khóa."""
    def fn(payload, ids):
        out = []
        for block in payload.split("<snippet ")[1:]:
            sid = block.split('"')[1]
            body = block.split(">", 1)[1].split("</snippet>")[0]
            for kw, lab in mapping.items():
                line = next((ln for ln in body.splitlines() if kw in ln), None)
                if line:
                    out.append({"id": sid, "label": lab, "quote": line.split(": ", 1)[1], "reason": "test"})
                    break
        return {"labels": out}
    return ScriptedLabeler(fn=fn)


def test_keywords_are_deterministic_and_safe():
    e = edge("currencyservice", port=7000, config_env_vars=["CURRENCY_ADDR", "bad;rm -rf", ""])
    assert build_keywords(e) == ["currencyservice", "CURRENCY_ADDR"]


def test_collect_snippets_skips_generated_and_splits_docs(repo):
    snippets, docs, generated = collect_snippets(repo / "otter-api", ["currencyservice"])
    assert [s.path for s in snippets] == ["main.py"] and generated == 1
    assert docs == ["README.md:2: - `currencyservice` (GRPC)"]
    assert "13: " in snippets[0].text and snippets[0].id == "s1"


def test_quote_must_be_verbatim(repo):
    snippets, _, _ = collect_snippets(repo / "otter-api", ["currencyservice"])
    warns = apply_labels(snippets, {"labels": [{"id": "s1", "label": "CALL", "quote": "calls currency", "reason": ""}]})
    assert snippets[0].label == "UNRELATED" and warns
    apply_labels(snippets, {"labels": [{"id": "s1", "label": "CALL",
                                        "quote": "with grpc.insecure_channel('currencyservice.shared-eval:7000') as ch:",
                                        "reason": ""}]})
    assert snippets[0].label == "CALL" and snippets[0].quote_verified
    with pytest.raises(ValueError):
        apply_labels(snippets, {"oops": []})


@pytest.mark.parametrize("call,traffic,config,reason,expected", [
    (True, 5, None, None, "CONFIDENT"),               # A3 thưa: CALL + lưu lượng
    (True, 0, "FOUND_STRUCTURAL", None, "CONFIDENT"),  # A4: CALL nhánh hiếm + config sạch
    (True, 0, None, None, "NEEDS_MONITORING"),         # A5: chỉ có code
    (False, 0, "FOUND_STRUCTURAL", None, "INSUFFICIENT_BASIS"),  # A6: config cũ, code legacy
    (False, 4, None, None, "INSUFFICIENT_BASIS"),      # A7: lưu lượng lạc -> KHÔNG loại
    (False, 0, "FOUND_UNRESOLVED", "SERVICE_NOT_FOUND", "REJECTED_WITH_EVIDENCE"),
    (False, 9, "FOUND_UNRESOLVED", "SERVICE_NOT_FOUND", "INSUFFICIENT_BASIS"),  # có lưu lượng -> không loại
])
def test_conclusion_rules(call, traffic, config, reason, expected):
    from tier2_agent.fixed_pipeline import Snippet

    snips = [Snippet("s1", "main.py", 1, 2, ["x"], "x", label="CALL" if call else "MENTION")]
    status, _ = conclude(edge("x", config_finding=config, config_unresolved_reason=reason), {"count": traffic}, snips)
    assert status == expected


def test_run_fixed_end_to_end_one_llm_call(repo):
    labeler = label_all({"insecure_channel": "CALL", "currencyservice": "CALL"})
    tr = Traffic(count=40)
    res = run_fixed(edge("currencyservice"), source_dirs={"otter-api": str(repo / "otter-api")},
                    traffic=tr, labeler=labeler)
    assert res.final_status == "CONFIDENT" and labeler.calls == 1 and res.llm_called
    assert tr.calls == [(f"{NS}|otter-api|{NS}|currencyservice", 7)]
    assert res.doc_mentions and json.loads(results_to_jsonl([res]))["final_status"] == "CONFIDENT"


def test_decoy_in_legacy_is_not_confirmed(repo):
    labeler = label_all({"adservice": "MENTION"})
    res = run_fixed(edge("adservice"), source_dirs={"otter-api": str(repo / "otter-api")},
                    traffic=Traffic(count=3), labeler=labeler)
    assert res.final_status == "INSUFFICIENT_BASIS" and res.snippets[0].path == "legacy/old_adservice.py"


def test_llm_schema_error_retried_once_then_safe_default(repo):
    labeler = ScriptedLabeler(script=[{"bad": 1}, {"bad": 2}])
    res = run_fixed(edge("currencyservice"), source_dirs={"otter-api": str(repo / "otter-api")},
                    traffic=Traffic(0), labeler=labeler)
    assert labeler.calls == 2 and res.llm_error and res.final_status == "INSUFFICIENT_BASIS"


def test_no_source_dir_or_no_match_skips_llm(repo):
    labeler = ScriptedLabeler(script=[])
    res = run_fixed(edge("paymentservice"), source_dirs={"otter-api": str(repo / "otter-api")},
                    traffic=Traffic(0), labeler=labeler)
    assert not res.llm_called and res.final_status == "INSUFFICIENT_BASIS"
    res = run_fixed(EdgeQuery(NS, "ghost", NS, "x"), source_dirs={}, traffic=Traffic(0), labeler=labeler)
    assert "không có thư mục source" in res.rule


def test_schema_enumerates_snippet_ids():
    s = labeling_schema(["s1", "s2"])
    assert s["properties"]["labels"]["items"]["properties"]["id"]["enum"] == ["s1", "s2"]


def test_works_on_generated_synthetic_sources(tmp_path):
    """Chạy trên code service cấy THẬT do infra/synthetic/codegen.py sinh: cạnh DEP có lời gọi
    trong main.py -> có đoạn mã; mồi nhử A6/A7 -> chỉ có đoạn trong legacy/."""
    import sys
    from datetime import date
    from pathlib import Path

    syn = Path(__file__).resolve().parents[2] / "infra" / "synthetic"
    sys.path.insert(0, str(syn))
    import codegen
    from synth_pool import generate_trials

    trials = generate_trials(2, window_start=date(2026, 12, 8))
    codegen.generate(trials, tmp_path)
    for t in trials:
        for svc in t.services:
            if svc.role != "app":
                continue
            for e in svc.edges:
                q = EdgeQuery(NS, svc.name, NS, e.destination, config_env_vars=[e.env_var] if e.env_var else [])
                snippets, _, _ = collect_snippets(tmp_path / "src" / t.trial_id / svc.name, build_keywords(q))
                paths = {s.path for s in snippets}
                if e.code_location in ("main", "rare"):
                    assert "main.py" in paths, (t.trial_id, svc.name, e.destination)
                elif e.code_location == "legacy":
                    assert paths and all(p.startswith("legacy/") for p in paths)


def test_openai_and_anthropic_labelers_force_tool_and_temperature_zero():
    from types import SimpleNamespace as NS_

    from tier2_agent.llm.labeling import AnthropicLabeler, OpenAILabeler

    seen = {}

    class OAI:
        class chat:
            class completions:
                @staticmethod
                def create(**kw):
                    seen["oai"] = kw
                    call = NS_(function=NS_(name="submit_labels", arguments='{"labels": []}'))
                    return NS_(choices=[NS_(message=NS_(tool_calls=[call]))], model="m",
                               usage=NS_(prompt_tokens=10, completion_tokens=3))

    class ANT:
        class messages:
            @staticmethod
            def create(**kw):
                seen["ant"] = kw
                return NS_(content=[NS_(type="tool_use", name="submit_labels", input={"labels": []})],
                           model="c", usage=NS_(input_tokens=7, output_tokens=2))

    o = OpenAILabeler("k", "gpt-x", client=OAI())
    assert o.label("p", ["s1"]) == {"labels": []} and o.last_usage["input_tokens"] == 10
    assert seen["oai"]["temperature"] == 0 and seen["oai"]["tool_choice"]["function"]["name"] == "submit_labels"
    a = AnthropicLabeler("k", "claude-x", client=ANT())
    assert a.label("p", ["s1"]) == {"labels": []} and a.last_usage["output_tokens"] == 2
    assert seen["ant"]["temperature"] == 0 and seen["ant"]["tool_choice"] == {"type": "tool", "name": "submit_labels"}
    with pytest.raises(ValueError):
        OpenAILabeler("k", "", client=OAI())
