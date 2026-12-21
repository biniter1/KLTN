"""Bộ kiểm E1–E4, bảng luật R/Q/X và pipeline B0–B4 (TIER2_AGENT_V2.md mục 5, 6, 8, 9.1)."""

from __future__ import annotations

import copy

import pytest

from tier2_agent.static import FAIL, PASS, UNKNOWN, load_cluster, scan_service
from tier2_agent.v2.evidence import (
    CALLS,
    CANNOT_DETERMINE,
    Q_EDGE_CHECK,
    Q_UNRESOLVED_SITE,
    EvidenceSchemaError,
    evidence_from_dict,
)
from tier2_agent.v2.pipeline import Tier1Candidate, build_questions, run_pipeline
from tier2_agent.v2.rules import Q, R, X, Decision, combine, decide
from tier2_agent.v2.verifier import Check, Verification, verify_evidence

from ..static.test_static_scan import NS, manifests, write

FILES = {
    "main.py": """
        import os
        from clients import post_json
        PAY = os.environ["PAY_URL"]
        def charge():
            post_json(PAY + "/charge", {})
        def unused():
            pass
        if __name__ == "__main__":
            charge()
    """,
    "clients.py": """
        import requests
        def post_json(url, body):
            return requests.post(url, json=body, timeout=5)
    """,
    "legacy/old.py": """
        import requests
        def go():
            requests.get("http://cart:7070/x")
    """,
}


@pytest.fixture
def world(tmp_path):
    root = write(tmp_path / "src" / "svc-a", FILES)
    cluster = load_cluster([manifests(tmp_path, env=[{"name": "PAY_URL", "value": "http://pay:8080"}])],
                           default_namespace=NS)
    sc = scan_service("svc-a", root, cluster, NS)
    return sc, cluster


def good_evidence(qid: str) -> dict:
    return {
        "question_id": qid,
        "verdict": CALLS,
        "destination": {"service": "pay", "namespace": NS, "port": 8080, "protocol": "HTTP"},
        "call_site": {"file": "clients.py", "line": 3},
        "chain": [
            {"file": "main.py", "line": 9, "quote": "charge()", "symbol": "<main>"},
            {"file": "main.py", "line": 5, "quote": 'post_json(PAY + "/charge", {})', "symbol": "charge"},
            {"file": "clients.py", "line": 3, "quote": "requests.post(url, json=body, timeout=5)"},
        ],
        "address_trace": [
            {"file": "main.py", "line": 3, "quote": 'PAY = os.environ["PAY_URL"]'},
            {"config": "env:PAY_URL", "value_host": "pay"},
        ],
    }


def question(sc):
    qs = build_questions([sc], [])
    assert [q.kind for q in qs] == [Q_UNRESOLVED_SITE]
    return qs[0]


# ---------------------------------------------------------------- schema
def test_schema_requires_destination_and_chain_for_calls():
    raw = good_evidence("q")
    del raw["chain"]
    with pytest.raises(EvidenceSchemaError):
        evidence_from_dict(raw)
    with pytest.raises(EvidenceSchemaError):
        evidence_from_dict({"question_id": "q", "verdict": "MAYBE"})
    with pytest.raises(EvidenceSchemaError):
        evidence_from_dict(good_evidence("q") | {"confidence": 0.9})
    assert evidence_from_dict({"question_id": "q", "verdict": CANNOT_DETERMINE}).chain == []


# ---------------------------------------------------------------- E1–E4
def test_good_evidence_passes_all_checks(world):
    sc, cluster = world
    q = question(sc)
    v = verify_evidence(evidence_from_dict(good_evidence(q.question_id)), q, sc, cluster)
    assert [c.status for c in v.checks().values()] == [PASS, PASS, PASS, PASS], v.to_dict()
    assert v.destination == (NS, "pay", 8080, "HTTP") and not v.static_dead
    assert decide(v, traffic_seen=False).group == R


def test_line_numbers_off_by_two_are_tolerated(world):
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["chain"][1]["line"] = 7
    v = verify_evidence(evidence_from_dict(raw), q, sc, cluster)
    assert v.e1.status == PASS and v.e3.status == PASS


def test_fabricated_quote_rejected(world):
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["chain"][1]["quote"] = 'post_json("http://pay:8080/charge", {})'
    v = verify_evidence(evidence_from_dict(raw), q, sc, cluster)
    assert v.e1.status == FAIL
    d = decide(v, traffic_seen=True)
    assert d.group == Q and "evidence_rejected" in d.flags


def test_path_outside_service_rejected(world):
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["chain"][0]["file"] = "../other/main.py"
    assert verify_evidence(evidence_from_dict(raw), q, sc, cluster).e1.status == FAIL


def test_e2_not_a_network_call(world):
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["call_site"] = {"file": "main.py", "line": 3}
    v = verify_evidence(evidence_from_dict(raw), q, sc, cluster)
    assert v.e2.status == FAIL


def test_e2_wrapper_call_accepted_and_protocol_checked(world):
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["call_site"] = {"file": "main.py", "line": 5}
    raw["chain"] = raw["chain"][:2]
    v = verify_evidence(evidence_from_dict(raw), q, sc, cluster)
    assert v.e2.status == PASS and "wrapper" in v.e2.detail
    raw2 = good_evidence(q.question_id)
    raw2["destination"]["protocol"] = "GRPC"
    assert verify_evidence(evidence_from_dict(raw2), q, sc, cluster).e2.status == FAIL


def test_e3_broken_hop_fails(world):
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["chain"][0] = {"file": "main.py", "line": 7, "quote": "pass", "symbol": "unused"}
    v = verify_evidence(evidence_from_dict(raw), q, sc, cluster)
    assert v.e3.status == FAIL


def test_e4_wrong_host_in_config_fails(world):
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["destination"]["service"] = "cart"
    raw["destination"]["port"] = 7070
    raw["address_trace"][-1]["value_host"] = "cart"
    v = verify_evidence(evidence_from_dict(raw), q, sc, cluster)
    assert v.e4.status == FAIL and "pay" in v.e4.detail


def test_e4_unknown_service_fails(world):
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["destination"]["service"] = "ghost"
    raw["address_trace"] = [{"file": "main.py", "line": 3, "quote": 'PAY = os.environ["PAY_URL"]'}]
    assert verify_evidence(evidence_from_dict(raw), q, sc, cluster).e4.status == FAIL


# ---------------------------------------------------------------- luật
def _v(e3=PASS, dead=False, e1=PASS):
    return Verification("static", Check(e1), Check(PASS), Check(e3), Check(PASS), static_dead=dead)


def test_rules_table():
    assert decide(_v(), traffic_seen=False).group == R
    assert decide(_v(e3=UNKNOWN), traffic_seen=False).group == Q
    assert decide(_v(e3=FAIL, dead=True), traffic_seen=False).group == X
    d = decide(_v(e3=FAIL, dead=True), traffic_seen=True)
    assert d.group == Q and "traffic_contradicts_code" in d.flags
    assert decide(_v(e3=FAIL, dead=True), traffic_seen=None).group == Q
    assert decide(None, traffic_seen=False).group == Q
    # B3: tắt E3 -> không có X, UNKNOWN ở E3 không cản R
    assert decide(_v(e3=UNKNOWN), traffic_seen=False, use_e3=False).group == R
    assert decide(_v(e3=FAIL, dead=True), traffic_seen=False, use_e3=False).group == R


def test_combine():
    assert combine([Decision(X), Decision(R)]).group == R
    assert combine([Decision(X), Decision(X)]).group == X
    assert combine([Decision(X), Decision(Q)]).group == Q
    assert combine([]).group == Q


# ---------------------------------------------------------------- pipeline
def test_b1_leaves_question_open_and_marks_dead_code(world):
    sc, cluster = world
    r = run_pipeline("B1", [sc], [], cluster)
    assert [(c.destination, c.decision.group) for c in r.candidates] == [("cart", X)]
    assert [q.kind for q in r.open_questions] == [Q_UNRESOLVED_SITE]
    cov = r.coverage[0]
    assert cov.blind and "unresolved_after_agent" in cov.reasons


def test_b4_agent_discovers_edge_that_scanner_missed(world):
    sc, cluster = world
    q = question(sc)
    answers = {q.question_id: evidence_from_dict(good_evidence(q.question_id))}
    r = run_pipeline("B4", [sc], [], cluster, answers=answers)
    pay = next(c for c in r.candidates if c.destination == "pay")
    assert pay.decision.group == R and pay.origins == {"agent"} and pay.never_observed
    assert r.open_questions == [] and not r.coverage[0].blind


def test_b4_fabricated_answer_does_not_create_r(world):
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["chain"][1]["quote"] = "made up"
    r = run_pipeline("B4", [sc], [], cluster, answers={q.question_id: evidence_from_dict(raw)})
    assert all(c.decision.group != R for c in r.candidates)
    assert [x.question_id for x in r.open_questions] == [q.question_id]


def test_b2_b3_use_answers_b1_ignores_them(world):
    sc, cluster = world
    q = question(sc)
    answers = {q.question_id: evidence_from_dict(good_evidence(q.question_id))}
    assert all(c.destination != "pay" for c in run_pipeline("B1", [sc], [], cluster, answers=answers).candidates)
    for cfg in ("B2", "B3"):
        r = run_pipeline(cfg, [sc], [], cluster, answers=answers)
        assert any(c.destination == "pay" and c.decision.group == R for c in r.candidates)
    # B3 tắt E3: cạnh code chết không còn là X
    b3 = run_pipeline("B3", [sc], [], cluster, answers=answers)
    assert next(c for c in b3.candidates if c.destination == "cart").decision.group == R


def test_tier1_merge_b0_strong_kept_and_edge_check_question(world):
    sc, cluster = world
    t1 = [
        Tier1Candidate("svc-a", NS, "cart", NS, 7070, "HTTP", "OBSERVED_STRONG", traffic_seen=True),
        Tier1Candidate("svc-a", NS, "redis", NS, 6379, "TCP", "OBSERVED_WEAK", traffic_seen=True),
    ]
    b0 = run_pipeline("B0", [sc], t1, cluster)
    assert {(c.destination, c.decision.group) for c in b0.candidates} == {("cart", R), ("redis", Q)}
    b1 = run_pipeline("B1", [sc], t1, cluster)
    cart = next(c for c in b1.candidates if c.destination == "cart")
    assert cart.decision.group == R and "tier1_strong_kept" in cart.decision.flags
    assert cart.origins == {"traffic", "static"}
    kinds = sorted(q.kind for q in b1.questions)
    assert kinds == [Q_EDGE_CHECK, Q_UNRESOLVED_SITE]


def test_dead_code_with_traffic_is_contradiction_not_x(world):
    sc, cluster = world
    t1 = [Tier1Candidate("svc-a", NS, "cart", NS, 7070, "HTTP", "OBSERVED_WEAK", traffic_seen=True)]
    cart = next(c for c in run_pipeline("B1", [sc], t1, cluster).candidates if c.destination == "cart")
    assert cart.decision.group == Q and "traffic_contradicts_code" in cart.decision.flags


def test_unknown_config_rejected():
    with pytest.raises(ValueError):
        run_pipeline("B9", [], [], None)


# ---------------------------------------------------------------- lưới an toàn
def test_coverage_flags(tmp_path):
    from tier2_agent.v2.coverage import service_coverage, never_observed_note

    go = write(tmp_path / "go-svc", {"main.go": "package main\n"})
    sc_go = scan_service("go-svc", go, None, NS)
    cov = service_coverage("go-svc", sc_go, [])
    assert cov.blind and cov.reasons == ["unsupported_language"]

    py = write(tmp_path / "py-svc", {"main.py": "import requests, importlib\nrequests.get(input())\n"
                                                "importlib.import_module(x)\ndef (:\n",
                                     "ok.py": "import requests, importlib\nrequests.get(input())\n"
                                              "importlib.import_module(x)\n"
                                              "if __name__ == '__main__':\n    pass\n"})
    cov = service_coverage("py-svc", scan_service("py-svc", py, None, NS), [])
    assert set(cov.reasons) == {"opaque_call_site", "parse_error", "dynamic_import_or_dispatch"}
    assert service_coverage("x", None, []).reasons == ["no_source"]
    assert not service_coverage("ok", scan_service("ok", write(tmp_path / "ok", {"m.py": "x = 1\n"}), None, NS),
                                []).blind
    assert never_observed_note("a", NS, None) == "chưa từng quan sát traffic"


def test_shared_wrapper_two_findings_one_from_dead_caller(tmp_path):
    files = {
        "main.py": """
            from lib import send
            def live():
                send("http://pay:8080/a")
            def dead():
                send("http://cart:7070/b")
            if __name__ == "__main__":
                live()
        """,
        "lib.py": """
            import requests
            def send(url):
                return requests.post(url)
        """}
    root = write(tmp_path / "src" / "svc-a", files)
    cluster = load_cluster([manifests(tmp_path)], default_namespace=NS)
    sc = scan_service("svc-a", root, cluster, NS)
    q = question(sc)

    def finding(dst, port, caller_line, caller_quote, entry):
        return evidence_from_dict({
            "question_id": q.question_id, "verdict": CALLS,
            "destination": {"service": dst, "namespace": NS, "port": port, "protocol": "HTTP"},
            "call_site": {"file": "lib.py", "line": 3},
            "chain": entry + [{"file": "main.py", "line": caller_line, "quote": caller_quote},
                              {"file": "lib.py", "line": 3, "quote": "return requests.post(url)"}],
            "address_trace": [{"file": "main.py", "line": caller_line, "quote": caller_quote}]})

    live = finding("pay", 8080, 3, 'send("http://pay:8080/a")', [{"file": "main.py", "line": 7, "quote": "live()"}])
    dead = finding("cart", 7070, 5, 'send("http://cart:7070/b")', [])
    r = run_pipeline("B4", [sc], [], cluster, answers={q.question_id: [live, dead]})
    groups = {c.destination: c.decision.group for c in r.candidates}
    assert groups == {"pay": R, "cart": Q}
    cart = next(c for c in r.candidates if c.destination == "cart")
    assert any("E3" in reason for reason in cart.decision.reasons)
    assert r.open_questions == []


def test_istio_canonical_name_used_as_source(tmp_path):
    """12/12: scraper mang nhãn app.kubernetes.io/name=vmagent -> Istio ghi nguồn là `vmagent`.
    Cạnh tĩnh phải dùng cùng tên để ghép với Tầng 1."""
    import yaml as _yaml

    root = write(tmp_path / "src" / "narwhal-core", {"main.py": """
        import requests
        from rt import job
        @job("n2")
        def probe():
            requests.get("http://pay:8080/metrics")
        if __name__ == "__main__":
            pass
    """})
    mpath = manifests(tmp_path, name="narwhal-core")
    docs = list(_yaml.safe_load_all(mpath.read_text()))
    for d in docs:
        if d["kind"] == "Deployment":
            d["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/name"] = "vmagent"
    mpath.write_text(_yaml.safe_dump_all(docs))
    cluster = load_cluster([mpath], default_namespace=NS)
    assert cluster.canonical_of("narwhal-core") == "vmagent"
    sc = scan_service("narwhal-core", root, cluster, NS)
    assert sc.canonical == "vmagent" and sc.edges[0].source == "vmagent"
    t1 = [Tier1Candidate("vmagent", NS, "pay", NS, None, "HTTP", "OBSERVED_STRONG", traffic_seen=True)]
    r = run_pipeline("B1", [sc], t1, cluster)
    assert [(c.source, c.destination, sorted(c.origins)) for c in r.candidates] == [
        ("vmagent", "pay", ["static", "traffic"])]


def test_config_only_tier1_candidate_merges_with_static_edge_of_other_protocol(world):
    """21/12 (dữ liệu thật): config evidence không biết giao thức -> Tầng 1 ghi TCP; cạnh code là
    GRPC. Phải là 1 ứng viên (khoá theo cặp), giao thức lấy theo code, không câu hỏi EDGE_CHECK thừa."""
    sc, cluster = world
    t1 = [Tier1Candidate("svc-a", NS, "cart", NS, 7070, "TCP", "NOT_OBSERVED", traffic_seen=False, has_config=True)]
    r = run_pipeline("B1", [sc], t1, cluster)
    cart = [c for c in r.candidates if c.destination == "cart"]
    assert len(cart) == 1 and cart[0].protocol == "HTTP" and cart[0].origins == {"config", "static"}
    assert not any(q.kind == Q_EDGE_CHECK for q in r.questions)


def test_wrapper_call_site_with_chain_ending_at_real_network_call(world):
    """21/12 (chạy thật D2): agent khai call_site là dòng gọi wrapper, chuỗi kết thúc ở lời gọi mạng thật
    bên trong wrapper. E2 chấp nhận qua wrapper thì E3 cũng phải chấp nhận."""
    sc, cluster = world
    q = question(sc)
    raw = good_evidence(q.question_id)
    raw["call_site"] = {"file": "main.py", "line": 5}
    v = verify_evidence(evidence_from_dict(raw), q, sc, cluster)
    assert v.e2.status == PASS and "wrapper" in v.e2.detail
    assert v.e3.status == PASS, v.e3.detail
    assert decide(v, traffic_seen=False).group == R


def test_verifier_fixes_from_real_d2_run(tmp_path):
    """22/12: 3 lỗi của BỘ KIỂM phát hiện khi đọc câu trả lời thật ở D2 (agent đúng, bộ kiểm bác nhầm):
    trích config.yaml, tiền tố số dòng của read_file, wrapper 2 tầng, địa chỉ trải nhiều dòng."""
    root = write(tmp_path / "src" / "svc-a", {
        "config.yaml": "services:\n  pay:\n    host: pay\n    port: 8080\n",
        "lib.py": """
            import requests
            def _send(url):
                return requests.post(url)
            def post_json(url):
                return _send(url)
        """,
        "main.py": """
            import yaml
            from lib import post_json
            from rt import job
            CFG = yaml.safe_load(open("config.yaml"))
            @job("x")
            def run():
                post_json("http://%s:%d" % (CFG["services"]["pay"]["host"], CFG["services"]["pay"]["port"]))
            if __name__ == "__main__":
                pass
        """})
    cluster = load_cluster([manifests(tmp_path)], default_namespace=NS)
    sc = scan_service("svc-a", root, cluster, NS)
    q = question(sc)
    raw = {
        "question_id": q.question_id, "verdict": CALLS,
        "destination": {"service": "pay", "namespace": NS, "port": 8080, "protocol": "HTTP"},
        "call_site": {"file": "main.py", "line": 7},          # dòng gọi wrapper ngoài cùng (2 tầng)
        "chain": [{"file": "main.py", "line": 6, "quote": "def run():"},
                  {"file": "main.py", "line": 7, "quote": "post_json(\"http://%s:%d\""},
                  {"file": "lib.py", "line": 5, "quote": "    5|     return _send(url)"},
                  {"file": "lib.py", "line": 3, "quote": "return requests.post(url)"}],
        "address_trace": [{"file": "config.yaml", "line": 3, "quote": "    host: pay"},
                          {"file": "config.yaml", "line": 4, "quote": "port: 8080"}]}
    v = verify_evidence(evidence_from_dict(raw), q, sc, cluster)
    assert [c.status for c in v.checks().values()] == [PASS, PASS, PASS, PASS], v.to_dict()
    raw["address_trace"] = [{"file": "config.yaml", "line": 3, "quote": "host: cart"}]
    assert verify_evidence(evidence_from_dict(raw), q, sc, cluster).e1.status == FAIL   # nội dung sai vẫn bị bác
