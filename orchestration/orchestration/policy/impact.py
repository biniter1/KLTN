"""Policy Impact Validator (MIGRATION_PLANNER_DESIGN.md mục 1.2–1.3).

Đầu vào: 1 bộ NetworkPolicy (YAML, tự sinh hay viết tay đều được), danh sách pod, và
dependency_current_state. Mô phỏng ngữ nghĩa NetworkPolicy của Kubernetes:
  - pod bị "cô lập chiều vào" nếu có ≥1 policy (cùng namespace, có Ingress trong policyTypes)
    chọn nó; khi đó chỉ kết nối khớp ≥1 luật ingress mới vào được. Chiều ra tương tự.
  - 1 kết nối đi được khi CẢ chiều ra của nguồn LẪN chiều vào của đích cho phép.
So với dependency:
  WOULD_BREAK              quan hệ thật (đã được phép — cùng luật với generator) bị chặn
  UNSUPPORTED_BY_EVIDENCE  luật mở cho 1 cặp mà không có traffic hay config nào
  COVERED                  quan hệ thật vẫn đi được
Verdict: BLOCKED nếu có WOULD_BREAK; PASSED_WITH_WARNINGS nếu chỉ có UNSUPPORTED; PASSED.
Ở chế độ ambient, chiều vào trong mesh được kiểm ở cổng HBONE 15008 (xem generator.py).
Giới hạn có chủ ý: ipBlock chỉ xét cho đích EXTERNAL (không có IP pod trong danh sách pod);
cổng TÊN không giải được -> ghi chú, coi như không khớp."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Optional

import yaml

from .generator import allow_basis
from .inventory import Inventory, Pod
from .selectors import HBONE_PORT, UnsupportedSelector, l4, match_selector, port_matches

VERDICTS = ("PASSED", "PASSED_WITH_WARNINGS", "BLOCKED")


class PolicyParseError(ValueError):
    pass


@dataclass
class NP:
    name: str
    namespace: str
    pod_selector: dict
    types: set
    ingress: list
    egress: list
    raw: dict

    @property
    def ref(self) -> str:
        return f"{self.namespace}/{self.name}"


def parse_policies(text: str, default_namespace: str = "default") -> tuple[list[NP], list[str]]:
    try:
        docs = [d for d in yaml.safe_load_all(text) if d]
    except yaml.YAMLError as exc:
        raise PolicyParseError(f"YAML không hợp lệ: {exc}") from exc
    flat = []
    for d in docs:
        if isinstance(d, dict) and d.get("kind") == "List":
            flat += d.get("items") or []
        else:
            flat.append(d)
    out, ignored = [], []
    for d in flat:
        if not isinstance(d, dict) or d.get("kind") != "NetworkPolicy":
            ignored.append(f"bỏ qua tài liệu {d.get('kind') if isinstance(d, dict) else type(d).__name__}")
            continue
        if d.get("apiVersion") != "networking.k8s.io/v1":
            ignored.append(f"bỏ qua {d.get('apiVersion')}/NetworkPolicy (chỉ xét networking.k8s.io/v1)")
            continue
        meta, spec = d.get("metadata") or {}, d.get("spec") or {}
        if "podSelector" not in spec:
            raise PolicyParseError(f"{meta.get('name')}: thiếu spec.podSelector")
        types = set(spec.get("policyTypes") or (["Ingress"] + (["Egress"] if "egress" in spec else [])))
        out.append(NP(meta.get("name", "?"), meta.get("namespace") or default_namespace, spec["podSelector"] or {},
                      types, spec.get("ingress") or [], spec.get("egress") or [], d))
    if not out:
        raise PolicyParseError("không có NetworkPolicy networking.k8s.io/v1 nào trong nội dung gửi lên")
    return out, ignored


class Model:
    def __init__(self, policies: list[NP], inv: Inventory, *, ambient: bool):
        self.policies, self.inv, self.ambient = policies, inv, ambient
        self.notes: list[str] = []
        self.selected: dict[str, list[Pod]] = {}
        for p in policies:
            self.selected[p.ref] = [pod for pod in inv.pods if pod.namespace == p.namespace
                                    and self._match(p.pod_selector, pod.label_map, p.ref)]

    def _match(self, selector, labels, where) -> bool:
        try:
            return match_selector(selector, labels)
        except UnsupportedSelector as exc:
            self.notes.append(f"{where}: {exc}")
            return False

    def isolating(self, pod: Pod, ptype: str) -> list[NP]:
        return [p for p in self.policies if ptype in p.types and pod in self.selected[p.ref]]

    def peer_pods(self, policy: NP, peer: dict) -> list[Pod]:
        if "ipBlock" in peer:
            return []
        ns_sel, pod_sel = peer.get("namespaceSelector"), peer.get("podSelector")
        out = []
        for pod in self.inv.pods:
            if ns_sel is None:
                if pod.namespace != policy.namespace:
                    continue
            elif not self._match(ns_sel, self.inv.ns_labels(pod.namespace), policy.ref):
                continue
            if pod_sel is not None and not self._match(pod_sel, pod.label_map, policy.ref):
                continue
            out.append(pod)
        return out

    def _rule_allows(self, policy, rule, key, other: Optional[Pod], proto, port, external: bool) -> bool:
        peers = rule.get(key)
        ok_port, named = port_matches(rule.get("ports"), proto, port)
        if named:
            self.notes.append(f"{policy.ref}: luật dùng cổng tên — không giải được từ danh sách pod")
        if not ok_port:
            return False
        if not peers:
            return True                                        # vắng `from`/`to` = mọi nơi
        for peer in peers:
            if "ipBlock" in peer:
                if external:
                    return True                                # không có IP đích — coi ipBlock là lối ra ngoài
                continue
            if other is not None and other in self.peer_pods(policy, peer):
                return True
        return False

    def side(self, pod: Pod, ptype: str, other: Optional[Pod], proto: str, port: Optional[int],
             external=False) -> tuple[bool, list[str]]:
        iso = self.isolating(pod, ptype)
        if not iso:
            return True, []
        key, field = ("from", "ingress") if ptype == "Ingress" else ("to", "egress")
        for p in iso:
            for rule in getattr(p, field):
                if self._rule_allows(p, rule, key, other, proto, port, external):
                    return True, [p.ref]
        return False, [p.ref for p in iso]


def _has_evidence(row: dict) -> bool:
    return bool((row.get("count") or 0) > 0 or row.get("config_finding"))


def analyze(policies: list[NP], inv: Inventory, rows: Iterable[dict], *, ambient: bool = False) -> dict:
    model = Model(policies, inv, ambient=ambient)
    rows = list(rows)
    report = {"verdict": None, "would_break": [], "unsupported_by_evidence": [], "covered": [],
              "needs_manual_selector": [], "unverifiable": [], "unaffected_real_edges": 0}

    for p in policies:
        if not model.selected[p.ref]:
            report["needs_manual_selector"].append({"policy": p.ref, "reason": "podSelector không khớp pod nào"})

    # ---- Bước B.1: quan hệ thật có bị chặn không
    real: dict = {}
    for r in rows:
        if allow_basis(r) and not r.get("dns_auto_allow"):
            real.setdefault(r["identity_key"], r)
    for key, r in sorted(real.items()):
        proto = l4(r.get("protocol"))
        port = r.get("port")
        external = r.get("scope") == "EXTERNAL"
        srcs = inv.pods_of(r["source_namespace"], r["source_canonical_service"])
        dsts = [] if external else inv.pods_of(r["destination_namespace"], r["destination_canonical_service"])
        touched = any(model.isolating(s, "Egress") for s in srcs) or any(model.isolating(d, "Ingress") for d in dsts)
        base = {"identity_key": key, "run_id": r.get("run_id"), "basis": allow_basis(r), "count": r.get("count"),
                "distinct_days": r.get("distinct_days"), "protocol": r.get("protocol"), "port": port}
        if not srcs or (not external and not dsts):
            report["unverifiable"].append({**base, "reason": "không có pod của nguồn/đích trong danh sách pod"})
            continue
        if not touched:
            report["unaffected_real_edges"] += 1
            continue
        if port is None:
            report["unverifiable"].append({**base, "reason": "quan hệ chưa có port"})
            continue
        in_port = HBONE_PORT if ambient else port
        in_proto = "TCP" if ambient else proto
        blocked = None
        for s in srcs:
            for d in (dsts or [None]):
                ok_out, by_out = model.side(s, "Egress", d, proto, port, external)
                if not ok_out:
                    blocked = {"side": "egress của nguồn", "policies": by_out, "pod": f"{s.namespace}/{s.name}"}
                    break
                if d is not None:
                    ok_in, by_in = model.side(d, "Ingress", s, in_proto, in_port)
                    if not ok_in:
                        blocked = {"side": "ingress của đích", "policies": by_in, "pod": f"{d.namespace}/{d.name}"}
                        break
            if blocked:
                break
        (report["would_break"] if blocked else report["covered"]).append({**base, **({"blocked_by": blocked} if blocked else {})})

    # ---- Bước B.2: luật mở cho cặp nào không có bằng chứng
    evid = defaultdict(set)                                    # (src_ns,src,dst_ns,dst) -> {port}
    for r in rows:
        if _has_evidence(r) or allow_basis(r):
            evid[(r["source_namespace"], r["source_canonical_service"], r["destination_namespace"],
                  r["destination_canonical_service"])].add(r.get("port"))
    grants: dict = {}
    for p in policies:
        targets = model.selected[p.ref]
        for field, key in (("ingress", "from"), ("egress", "to")):
            for rule in getattr(p, field):
                infra = _infra_rule(rule, key)
                if infra:
                    continue
                ports = [e.get("port") for e in rule.get("ports") or [] if e.get("port") != HBONE_PORT] or ["*"]
                peers = rule.get(key)
                if not peers:
                    grants.setdefault((p.ref, field, "*", "mọi nơi"), {"policy": p.ref, "direction": field,
                        "proposed_edge": f"{'mọi nguồn' if field == 'ingress' else 'mọi đích'} ↔ {p.ref}",
                        "ports": ports, "note": "luật không giới hạn bên kia — mở rộng hơn mọi quan hệ đã thấy"})
                    continue
                for peer in peers:
                    if "ipBlock" in peer:
                        cidr = peer["ipBlock"].get("cidr")
                        grants.setdefault((p.ref, field, cidr), {"policy": p.ref, "direction": field,
                            "proposed_edge": f"{cidr} ↔ {p.ref}", "ports": ports,
                            "note": "ipBlock — công cụ không có IP để đối chiếu, cần người xác nhận"})
                        continue
                    for o in model.peer_pods(p, peer):
                        for t in targets:
                            src, dst = (o, t) if field == "ingress" else (t, o)
                            pair = (src.namespace, src.canonical, dst.namespace, dst.canonical)
                            seen_ports = evid.get(pair, set())
                            for port in ports:
                                if pair in evid and (port == "*" or port in seen_ports or None in seen_ports):
                                    continue
                                k = (pair, port)
                                g = grants.setdefault(k, {"policy": p.ref, "direction": field,
                                    "proposed_edge": f"{pair[0]}/{pair[1]} → {pair[2]}/{pair[3]}", "ports": [port],
                                    "note": "không thấy traffic/config nào cho cặp này" if pair not in evid
                                    else "có quan hệ nhưng ở cổng khác"})
    report["unsupported_by_evidence"] = sorted(grants.values(), key=lambda g: (g["policy"], g["proposed_edge"]))
    report["notes"] = sorted(set(model.notes))
    report["verdict"] = ("BLOCKED" if report["would_break"] else
                         "PASSED_WITH_WARNINGS" if report["unsupported_by_evidence"] else "PASSED")
    report["counts"] = {k: len(report[k]) for k in ("would_break", "unsupported_by_evidence", "covered",
                                                    "needs_manual_selector", "unverifiable")}
    report["counts"]["unaffected_real_edges"] = report["unaffected_real_edges"]
    report["policies"] = [p.ref for p in policies]
    return report


def _infra_rule(rule: dict, key: str) -> bool:
    """Luật hạ tầng do generator thêm (DNS, probe ambient) — không coi là cấp quyền nghiệp vụ."""
    peers = rule.get(key) or []
    if any((pr.get("podSelector") or {}).get("matchLabels") == {"k8s-app": "kube-dns"} for pr in peers):
        return True
    if any((pr.get("ipBlock") or {}).get("cidr") == "169.254.7.127/32" for pr in peers):
        return True
    return False
