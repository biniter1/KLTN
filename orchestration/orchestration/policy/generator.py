"""Sinh NetworkPolicy từ các quan hệ ĐÃ ĐƯỢC PHÉP trong dependency_current_state.

Quan hệ được phép (đúng luật cổng ra của báo cáo mục 3.10):
  - admin đã duyệt (APPROVE / SUBMIT_PORT / OVERRIDE_WITH_JUSTIFICATION ở human_decisions), hoặc
  - Tầng 1 tự kết luận OBSERVED_STRONG mà không cần người xem, hoặc
  - cho phép tự động có lý do (auto_allow_reason, vd. VERIFIED_MONITORING).
Bị loại: admin REJECT; còn chờ duyệt; chưa có port (NEEDS_MANUAL_PORT / PORT_CONFLICT chưa có
SUBMIT_PORT); scope EXTERNAL (cần egress gateway, không tự sinh ipBlock); DNS (đã có luật chung).

Bộ YAML sinh ra cho mỗi namespace: 1 policy mặc định chặn cả 2 chiều, 1 policy cho phép DNS,
và với mỗi service 1 policy ingress (`zt-in-<svc>`) + 1 policy egress (`zt-out-<svc>`). Chế độ
`ambient` (Istio ambient): traffic trong mesh tới pod qua cổng HBONE 15008, nên mỗi luật mở
thêm 15008 và cho phép probe kubelet từ 169.254.7.127; khi đó NetworkPolicy chỉ còn kiểm soát
được CẶP pod — kiểm soát theo cổng phải làm ở AuthorizationPolicy của Istio."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Optional

import yaml

from ..api.review import edge_port_reason
from .inventory import CANONICAL_KEYS, Inventory
from .selectors import HBONE_PORT, l4

GENERATED_LABEL = "kltn.zt/generated-by"
APPROVING_ACTIONS = {"APPROVE", "SUBMIT_PORT", "OVERRIDE_WITH_JUSTIFICATION"}
AMBIENT_PROBE_CIDR = "169.254.7.127/32"


@dataclass(frozen=True)
class AllowedEdge:
    src_ns: str
    src: str
    dst_ns: str
    dst: str
    protocol: str
    port: int
    basis: str
    identity_key: str
    run_id: Optional[str] = None


@dataclass
class Selection:
    edges: list[AllowedEdge] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)     # quan hệ được phép nhưng chưa sinh được rule
    pending: int = 0                                       # còn chờ người duyệt / chưa đủ tin cậy
    rejected: int = 0


def _payload(row: dict) -> dict:
    raw = row.get("decision_payload")
    if isinstance(raw, str) and raw:
        try:
            return json.loads(raw)
        except ValueError:
            return {}
    return raw or {}


def allow_basis(row: dict) -> Optional[str]:
    action = row.get("decision_action")
    if action == "REJECT":
        return None
    if action in APPROVING_ACTIONS:
        return f"ADMIN_{action}"
    if row.get("auto_allow_reason"):
        return row["auto_allow_reason"]
    if row.get("dependency_status") == "OBSERVED_STRONG" and not row.get("needs_human_review"):
        return "OBSERVED_STRONG"
    return None


def select_edges(rows: Iterable[dict]) -> Selection:
    sel = Selection()
    seen: dict[tuple, AllowedEdge] = {}
    rejected_keys = set()
    for row in rows:
        if row.get("decision_action") == "REJECT":
            sel.rejected += 1
            rejected_keys.add(row["identity_key"])
            continue
        if row.get("dns_auto_allow"):
            continue
        basis = allow_basis(row)
        if basis is None:
            sel.pending += 1
            continue
        base = {"identity_key": row["identity_key"], "run_id": row.get("run_id"), "basis": basis}
        if row.get("scope") == "EXTERNAL":
            sel.skipped.append({**base, "reason": "EXTERNAL",
                                "note": "đích ngoài cụm: cần egress gateway/ServiceEntry, không tự sinh ipBlock"})
            continue
        port = row.get("port")
        if row.get("decision_action") == "SUBMIT_PORT":
            port = _payload(row).get("port", port)
        else:
            reason = edge_port_reason(row)
            if reason:
                sel.skipped.append({**base, "reason": reason, "note": "chưa có port chắc chắn — admin nhập port ở hàng đợi"})
                continue
        e = AllowedEdge(row["source_namespace"], row["source_canonical_service"], row["destination_namespace"],
                        row["destination_canonical_service"], (row.get("protocol") or "TCP").upper(), int(port),
                        basis, row["identity_key"], row.get("run_id"))
        seen.setdefault((e.src_ns, e.src, e.dst_ns, e.dst, l4(e.protocol), e.port), e)
    # REJECT ở 1 trial thắng cho phép ở trial khác cùng identity_key (gộp nhiều trial)
    sel.edges = [e for e in seen.values() if e.identity_key not in rejected_keys]
    return sel


def k8s_name(prefix: str, name: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    return (prefix + s)[:63].rstrip("-")


def selector_for(inv: Inventory, ns: str, canonical: str) -> tuple[Optional[dict], Optional[str]]:
    """matchLabels chọn ĐÚNG các pod của service (không thừa, không thiếu) — mục 3b TIER1_DESIGN:
    không tìm được thì NEEDS_MANUAL_SELECTOR, không đoán."""
    pods = inv.pods_of(ns, canonical)
    if not pods:
        return None, "không có pod nào của service này trong danh sách pod"
    mine = set(pods)
    ns_pods = [p for p in inv.pods if p.namespace == ns]
    common = set(pods[0].labels)
    for p in pods[1:]:
        common &= set(p.labels)
    ordered = [kv for k in CANONICAL_KEYS for kv in common if kv[0] == k]
    ordered += sorted(kv for kv in common if kv not in ordered)
    for kv in ordered:
        if {p for p in ns_pods if kv in p.labels} == mine:
            return {kv[0]: kv[1]}, None
    if common and {p for p in ns_pods if common <= set(p.labels)} == mine:
        return dict(sorted(common)), None
    return None, "nhãn của service này trùng với pod của service khác"


def _ports(protocol: str, ports: Iterable[int], ambient: bool) -> list[dict]:
    out = [{"protocol": l4(protocol), "port": p} for p in sorted(set(ports))]
    if ambient and not any(o["protocol"] == "TCP" and o["port"] == HBONE_PORT for o in out):
        out.append({"protocol": "TCP", "port": HBONE_PORT})
    return out


def _meta(name: str, ns: str, extra: Optional[dict] = None) -> dict:
    m = {"name": name, "namespace": ns, "labels": {GENERATED_LABEL: "migration-planner"}}
    if extra:
        m["annotations"] = extra
    return m


@dataclass
class Bundle:
    policies: list[dict]
    needs_manual_selector: list[dict]
    edges_in_yaml: list[AllowedEdge]

    def yaml(self) -> str:
        return yaml.safe_dump_all(self.policies, sort_keys=False, allow_unicode=True)


def render_bundle(edges: list[AllowedEdge], inv: Inventory, *, namespaces: Optional[Iterable[str]] = None,
                  ambient: bool = False, dns: bool = True) -> Bundle:
    manual: list[dict] = []
    sel_cache: dict = {}

    def sel(ns, svc):
        if (ns, svc) not in sel_cache:
            sel_cache[(ns, svc)] = selector_for(inv, ns, svc)
        return sel_cache[(ns, svc)]

    ok: list[AllowedEdge] = []
    for e in edges:
        bad = [(side, ns, svc, sel(ns, svc)[1]) for side, ns, svc in (("nguồn", e.src_ns, e.src), ("đích", e.dst_ns, e.dst))
               if sel(ns, svc)[0] is None]
        if bad:
            for side, ns, svc, why in bad:
                manual.append({"identity_key": e.identity_key, "side": side, "namespace": ns, "service": svc, "reason": why})
        else:
            ok.append(e)

    nss = sorted(set(namespaces or ()) | {e.src_ns for e in ok} | {e.dst_ns for e in ok})
    policies: list[dict] = []
    for ns in nss:
        policies.append({"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
                         "metadata": _meta("zt-default-deny", ns),
                         "spec": {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}})
        if dns:
            policies.append({"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
                             "metadata": _meta("zt-allow-dns", ns),
                             "spec": {"podSelector": {}, "policyTypes": ["Egress"], "egress": [{
                                 "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                                         "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
                                 "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]}]}})
        if ambient:
            policies.append({"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
                             "metadata": _meta("zt-allow-ambient-probes", ns,
                                               {"kltn.zt/note": "Istio ambient SNAT probe kubelet về 169.254.7.127"}),
                             "spec": {"podSelector": {}, "policyTypes": ["Ingress"],
                                      "ingress": [{"from": [{"ipBlock": {"cidr": AMBIENT_PROBE_CIDR}}]}]}})

    def peer(ns, svc):
        return {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ns}},
                "podSelector": {"matchLabels": sel(ns, svc)[0]}}

    def grouped(key_side):
        g = defaultdict(lambda: defaultdict(lambda: {"ports": set(), "keys": []}))
        for e in ok:
            owner = (e.dst_ns, e.dst) if key_side == "in" else (e.src_ns, e.src)
            other = (e.src_ns, e.src) if key_side == "in" else (e.dst_ns, e.dst)
            slot = g[owner][(other, l4(e.protocol))]
            slot["ports"].add(e.port)
            slot["keys"].append(e.identity_key)
        return g

    for side, field_name, peer_key, ptype, prefix in (("in", "ingress", "from", "Ingress", "zt-in-"),
                                                      ("out", "egress", "to", "Egress", "zt-out-")):
        for (ns, svc), others in sorted(grouped(side).items()):
            rules, keys = [], []
            for ((ons, osvc), proto), slot in sorted(others.items()):
                rules.append({peer_key: [peer(ons, osvc)], "ports": _ports(proto, slot["ports"], ambient)})
                keys += slot["keys"]
            policies.append({"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
                             "metadata": _meta(k8s_name(prefix, svc), ns,
                                               {"kltn.zt/identity-keys": json.dumps(sorted(set(keys)), ensure_ascii=False)}),
                             "spec": {"podSelector": {"matchLabels": sel(ns, svc)[0]}, "policyTypes": [ptype],
                                      field_name: rules}})
    return Bundle(policies, manual, ok)
