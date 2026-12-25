"""Sinh NetworkPolicy + Policy Impact Validator (MIGRATION_PLANNER_DESIGN.md mục 1)."""
import json

import pytest
import yaml

from orchestration.policy.generator import render_bundle, select_edges, selector_for
from orchestration.policy.impact import PolicyParseError, analyze, parse_policies
from orchestration.policy.inventory import parse_inventory

NS = "shop"
PODS = [
    {"namespace": NS, "name": "frontend", "labels": {"app": "frontend"}, "service_account": "frontend"},
    {"namespace": NS, "name": "cart", "labels": {"app": "cart"}, "service_account": "cart"},
    {"namespace": NS, "name": "cart-2", "labels": {"app": "cart"}, "service_account": "cart"},
    {"namespace": NS, "name": "redis", "labels": {"app": "redis"}, "service_account": "default"},
    {"namespace": NS, "name": "pay", "labels": {"app": "pay", "tier": "x"}, "service_account": "pay"},
    {"namespace": "mon", "name": "scraper", "labels": {"app.kubernetes.io/name": "vmagent", "app": "scr"}},
]


def inv():
    return parse_inventory(json.dumps(PODS))


def row(src, dst, port, status="OBSERVED_STRONG", count=100, **kw):
    sns = kw.pop("src_ns", NS)
    r = {"identity_key": f"{sns}|{src}|{src}|{NS}|{dst}|GRPC|{port}", "run_id": "t1", "source_namespace": sns,
         "source_canonical_service": src, "destination_namespace": NS, "destination_canonical_service": dst,
         "protocol": "GRPC", "port": port, "dependency_status": status, "count": count, "scope": "IN_CLUSTER",
         "flags": "[]", "port_source": "observed", "needs_human_review": 0, "dns_auto_allow": 0,
         "auto_allow_reason": None, "decision_action": None, "decision_payload": None, "config_finding": None}
    r.update(kw)
    return r


ROWS = [row("frontend", "cart", 7070), row("cart", "redis", 6379),
        row("vmagent", "pay", 9090, status="OBSERVED_WEAK", auto_allow_reason="VERIFIED_MONITORING", src_ns="mon"),
        row("frontend", "pay", 50051, status="OBSERVED_WEAK"),                    # chờ duyệt
        row("pay", "redis", 6379, status="NOT_OBSERVED", count=0, decision_action="REJECT")]


def bundle_text(rows=ROWS, **kw):
    sel = select_edges(rows)
    return render_bundle(sel.edges, inv(), **kw).yaml()


def test_select_edges_follows_exit_gate_rules():
    sel = select_edges(ROWS + [row("pay", "cart", None, decision_action="SUBMIT_PORT",
                                   decision_payload=json.dumps({"port": 7070})),
                               row("cart", "pay", None),                                      # thiếu port
                               row("frontend", "redis", 443, scope="EXTERNAL")])
    pairs = {(e.src, e.dst, e.port, e.basis) for e in sel.edges}
    assert pairs == {("frontend", "cart", 7070, "OBSERVED_STRONG"), ("cart", "redis", 6379, "OBSERVED_STRONG"),
                     ("vmagent", "pay", 9090, "VERIFIED_MONITORING"), ("pay", "cart", 7070, "ADMIN_SUBMIT_PORT")}
    assert sel.pending == 1 and sel.rejected == 1
    assert {s["reason"] for s in sel.skipped} == {"NEEDS_MANUAL_PORT", "EXTERNAL"}


def test_selector_is_exact_or_manual():
    i = inv()
    assert selector_for(i, NS, "cart") == ({"app": "cart"}, None)
    assert selector_for(i, "mon", "vmagent")[0] == {"app.kubernetes.io/name": "vmagent"}
    sel, why = selector_for(i, NS, "ghost")
    assert sel is None and "không có pod" in why
    # nhãn trùng giữa 2 service -> không đoán
    clash = parse_inventory(json.dumps([
        {"namespace": NS, "name": "a", "labels": {"service.istio.io/canonical-name": "a", "app": "web"}},
        {"namespace": NS, "name": "b", "labels": {"app": "web"}}]))
    assert selector_for(clash, NS, "web")[0] is None


def test_generated_bundle_passes_its_own_check():
    text = bundle_text()
    docs = list(yaml.safe_load_all(text))
    names = {(d["metadata"]["namespace"], d["metadata"]["name"]) for d in docs}
    assert (NS, "zt-default-deny") in names and ("mon", "zt-default-deny") in names
    assert (NS, "zt-in-cart") in names and (NS, "zt-out-frontend") in names
    pols, _ = parse_policies(text)
    rep = analyze(pols, inv(), ROWS)
    assert rep["verdict"] == "PASSED"
    assert rep["counts"]["covered"] == 3 and rep["counts"]["would_break"] == 0


def test_hand_written_deny_breaks_real_edges():
    deny = """
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: lock-cart, namespace: shop}
spec:
  podSelector: {matchLabels: {app: cart}}
  policyTypes: [Ingress]
"""
    pols, _ = parse_policies(deny)
    rep = analyze(pols, inv(), ROWS)
    assert rep["verdict"] == "BLOCKED"
    wb = rep["would_break"]
    assert [w["identity_key"].split("|")[1] for w in wb] == ["frontend"]
    assert wb[0]["blocked_by"] == {"side": "ingress của đích", "policies": ["shop/lock-cart"], "pod": "shop/cart"}
    assert rep["counts"]["unaffected_real_edges"] == 2


def test_wrong_port_breaks_and_wide_rule_warns():
    text = """
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: cart-in, namespace: shop}
spec:
  podSelector: {matchLabels: {app: cart}}
  policyTypes: [Ingress]
  ingress:
  - from: [{podSelector: {matchLabels: {app: frontend}}}]
    ports: [{protocol: TCP, port: 8080}]
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: redis-open, namespace: shop}
spec:
  podSelector: {matchLabels: {app: redis}}
  ingress: [{}]
"""
    rep = analyze(parse_policies(text)[0], inv(), ROWS)
    assert rep["verdict"] == "BLOCKED"
    assert {w["identity_key"].split("|")[1] for w in rep["would_break"]} == {"frontend"}
    assert any(u["policy"] == "shop/redis-open" and "mọi" in u["note"] for u in rep["unsupported_by_evidence"])
    assert any(u["policy"] == "shop/cart-in" and u["ports"] == [8080] for u in rep["unsupported_by_evidence"])


def test_unsupported_pair_only_warns():
    text = bundle_text().replace("app: frontend", "app: frontend") + """---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: extra, namespace: shop}
spec:
  podSelector: {matchLabels: {app: pay}}
  policyTypes: [Ingress]
  ingress:
  - from: [{podSelector: {matchLabels: {app: redis}}}]
    ports: [{protocol: TCP, port: 1234}]
"""
    rep = analyze(parse_policies(text)[0], inv(), ROWS)
    assert rep["verdict"] == "PASSED_WITH_WARNINGS"
    assert [u["proposed_edge"] for u in rep["unsupported_by_evidence"]] == ["shop/redis → shop/pay"]


def test_ambient_mode_needs_hbone_port():
    rows = ROWS[:2]
    text = bundle_text(rows, ambient=True)
    assert "15008" in text and "169.254.7.127/32" in text
    assert analyze(parse_policies(text)[0], inv(), rows, ambient=True)["verdict"] == "PASSED"
    plain = bundle_text(rows)                         # không mở 15008 mà cụm chạy ambient -> gãy
    assert analyze(parse_policies(plain)[0], inv(), rows, ambient=True)["verdict"] == "BLOCKED"


def test_selector_matching_nothing_is_reported_and_bad_input_rejected():
    text = """
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: typo, namespace: shop}
spec:
  podSelector: {matchExpressions: [{key: app, operator: In, values: [cartt]}]}
  policyTypes: [Ingress]
"""
    rep = analyze(parse_policies(text)[0], inv(), ROWS)
    assert rep["needs_manual_selector"] == [{"policy": "shop/typo", "reason": "podSelector không khớp pod nào"}]
    with pytest.raises(PolicyParseError):
        parse_policies("kind: ConfigMap\napiVersion: v1\n")
    with pytest.raises(PolicyParseError):
        parse_policies("a: [")


def test_inventory_from_manifests_and_kubectl_json():
    manifest = """
apiVersion: apps/v1
kind: Deployment
metadata: {name: web, namespace: shop}
spec:
  template:
    metadata: {labels: {app: web}}
    spec: {serviceAccountName: web}
"""
    i = parse_inventory(manifest)
    assert [(p.namespace, p.canonical, p.service_account) for p in i.pods] == [("shop", "web", "web")]
    kubectl = {"kind": "List", "items": [{"kind": "Pod", "metadata": {"name": "web-1", "namespace": "shop",
                                                                      "labels": {"app": "web"}},
                                          "spec": {"serviceAccountName": "web"}}]}
    assert parse_inventory(json.dumps(kubectl)).pods[0].canonical == "web"
