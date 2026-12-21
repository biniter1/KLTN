"""Hợp nhất ứng viên và chạy các cấu hình B0–B4 (TIER2_AGENT_V2.md mục 8, 9.1).

C = C_traffic ∪ C_config (Tầng 1) ∪ C_static (máy quét) ∪ cạnh agent tìm ra.
Mỗi cạnh ghi rõ đến từ nguồn nào để đo đóng góp của từng nguồn.

- B0: chỉ Tầng 1 (STRONG -> R, còn lại -> Q).
- B1: B0 + máy quét + E1–E4 + luật, không LLM; điểm gọi UNRESOLVED thành câu hỏi bỏ ngỏ (Q).
- B2/B3/B4: B1 + câu trả lời cho các câu hỏi (B2 quy trình cố định, B3 agent tắt E3, B4 đầy đủ).
  Câu trả lời đến từ ngoài vào (`answers`), module này không gọi LLM.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..static.k8s_targets import ClusterInfo
from ..static.models import RESOLVED, UNRESOLVED
from ..static.scan import ServiceScan
from .coverage import ServiceCoverage, never_observed_note, service_coverage
from .evidence import CALLS, Q_EDGE_CHECK, Q_UNRESOLVED_SITE, Evidence, Question
from .rules import Q, R, X, Decision, combine, decide
from .verifier import Verification, verify_evidence, verify_static_site

ORIGIN_TRAFFIC = "traffic"
ORIGIN_CONFIG = "config"
ORIGIN_STATIC = "static"
ORIGIN_AGENT = "agent"
CONFIGS = ("B0", "B1", "B2", "B3", "B4")
STRONG = "OBSERVED_STRONG"


@dataclass
class Tier1Candidate:
    source: str
    source_namespace: str
    destination: str
    destination_namespace: Optional[str]
    port: Optional[int]
    protocol: str
    status: str                 # trạng thái Tầng 1 (OBSERVED_STRONG / OBSERVED_WEAK / ...)
    traffic_seen: bool
    has_config: bool = False


@dataclass
class CandidateResult:
    source: str
    source_namespace: str
    destination: str
    destination_namespace: Optional[str]
    port: Optional[int]
    protocol: str
    origins: set[str] = field(default_factory=set)
    tier1_status: Optional[str] = None
    traffic_seen: Optional[bool] = None
    verifications: list[Verification] = field(default_factory=list)
    decision: Decision = field(default_factory=lambda: Decision(Q, ["chưa xét"]))
    never_observed: bool = False
    note: str = ""
    protocol_tentative: bool = False    # giao thức chỉ đoán từ config, sẽ bị thay bởi code/traffic

    @property
    def key(self) -> tuple:
        # Khoá theo CẶP (giống pair_key của Tầng 1 và ground truth): config evidence không biết
        # giao thức (Tầng 1 ghi TCP), không được tách thành cạnh riêng với cạnh code/traffic.
        return (self.source_namespace, self.source, self.destination_namespace, self.destination)

    def to_dict(self) -> dict:
        return {
            "source": self.source, "source_namespace": self.source_namespace,
            "destination": self.destination, "destination_namespace": self.destination_namespace,
            "port": self.port, "protocol": self.protocol, "origins": sorted(self.origins),
            "tier1_status": self.tier1_status, "traffic_seen": self.traffic_seen,
            "decision": self.decision.to_dict(), "never_observed": self.never_observed, "note": self.note,
            "verifications": [v.to_dict() for v in self.verifications],
        }


@dataclass
class PipelineResult:
    config: str
    candidates: list[CandidateResult]
    questions: list[Question]
    open_questions: list[Question]          # câu hỏi chưa có chứng cứ đạt (admin phải tự xem)
    coverage: list[ServiceCoverage]

    def groups(self) -> dict[str, int]:
        out = {R: 0, Q: 0, X: 0}
        for c in self.candidates:
            out[c.decision.group] += 1
        return out

    def to_dict(self) -> dict:
        return {"config": self.config, "groups": self.groups(),
                "candidates": [c.to_dict() for c in self.candidates],
                "questions": [q.to_dict() for q in self.questions],
                "open_questions": [q.question_id for q in self.open_questions],
                "coverage": [c.to_dict() for c in self.coverage]}


# ---------------------------------------------------------------- câu hỏi
def build_questions(scans: list[ServiceScan], tier1: list[Tier1Candidate]) -> list[Question]:
    qs: list[Question] = []
    static_pairs = set()
    for sc in scans:
        for s in sc.call_sites:
            if s.in_test:
                continue
            if s.status == UNRESOLVED:
                qs.append(Question(question_id=f"q:{s.site_id}", service=sc.service, namespace=sc.namespace,
                                   kind=Q_UNRESOLVED_SITE, site_id=s.site_id, file=s.file, line=s.line,
                                   hint=s.reason))
            elif s.status == RESOLVED and s.target:
                static_pairs.add((sc.canonical or sc.service, s.target.service))
    scanned = {(sc.canonical or sc.service): sc.service for sc in scans if sc.python_files}
    for c in tier1:
        if c.status == STRONG or c.source not in scanned:
            continue
        if (c.source, c.destination) in static_pairs:
            continue
        qs.append(Question(question_id=f"e:{c.source}->{c.destination}:{c.port}/{c.protocol}",
                           service=scanned[c.source], namespace=c.source_namespace, kind=Q_EDGE_CHECK,
                           destination=c.destination, port=c.port, protocol=c.protocol,
                           hint=f"Tầng 1: {c.status}"))
    return qs


# ---------------------------------------------------------------- hợp nhất
def _get(cands: dict[tuple, CandidateResult], src_ns, src, dst_ns, dst, port, protocol,
         tentative: bool = False) -> CandidateResult:
    key = (src_ns, src, dst_ns, dst)
    c = cands.get(key)
    if c is None:
        c = CandidateResult(src, src_ns, dst, dst_ns, port, protocol, protocol_tentative=tentative)
        cands[key] = c
        return c
    if c.protocol_tentative and not tentative:
        c.protocol, c.port, c.protocol_tentative = protocol, port, False
    elif c.port is None and port is not None:
        c.port = port
    return c


def run_pipeline(config: str, scans: list[ServiceScan], tier1: list[Tier1Candidate],
                 cluster: Optional[ClusterInfo], *, answers: Optional[dict[str, Evidence | list[Evidence]]] = None,
                 traffic_available: bool = True) -> PipelineResult:
    if config not in CONFIGS:
        raise ValueError(f"cấu hình lạ: {config}")
    use_e3 = config != "B3"
    cands: dict[tuple, CandidateResult] = {}
    for t in tier1:
        c = _get(cands, t.source_namespace, t.source, t.destination_namespace, t.destination, t.port, t.protocol,
                 tentative=not t.traffic_seen)
        c.tier1_status = t.status
        c.traffic_seen = t.traffic_seen or bool(c.traffic_seen)
        if t.traffic_seen:
            c.origins.add(ORIGIN_TRAFFIC)
        if t.has_config:
            c.origins.add(ORIGIN_CONFIG)

    questions: list[Question] = []
    open_q: list[Question] = []
    by_service = {sc.service: sc for sc in scans}
    if config != "B0":
        for sc in scans:
            for s in sc.call_sites:
                if s.in_test or s.status != RESOLVED or s.target is None:
                    continue
                t = s.target
                c = _get(cands, sc.namespace, sc.canonical or sc.service, t.namespace, t.service, t.port, t.protocol)
                c.origins.add(ORIGIN_STATIC)
                c.verifications.append(verify_static_site(s, cluster))
        questions = build_questions(scans, tier1)
        answers = answers or {}
        for q in questions:
            got = answers.get(q.question_id) if config in ("B2", "B3", "B4") else None
            evs = [] if got is None else (got if isinstance(got, list) else [got])
            sc = by_service.get(q.service)
            if not evs or sc is None:
                open_q.append(q)
                continue
            any_r = False
            for ev in evs:
                v = verify_evidence(ev, q, sc, cluster)
                if ev.verdict != CALLS or v.destination is None or not ev.destination_service:
                    continue
                dst_ns, dst, port, proto = v.destination
                c = _get(cands, sc.namespace, sc.canonical or sc.service, dst_ns, dst, port, proto)
                c.origins.add(ORIGIN_AGENT)
                c.verifications.append(v)
                seen = c.traffic_seen if c.traffic_seen is not None else (False if traffic_available else None)
                any_r = any_r or decide(v, seen, use_e3=use_e3).group == R
            if not any_r:
                open_q.append(q)

    for c in cands.values():
        if c.traffic_seen is None:
            c.traffic_seen = False if traffic_available else None
        if config == "B0" or not c.verifications:
            if c.tier1_status == STRONG:
                c.decision = Decision(R, ["Tầng 1: OBSERVED_STRONG"])
            else:
                why = f"Tầng 1: {c.tier1_status}" if c.tier1_status else "không có chứng cứ"
                extra = [] if config == "B0" else ["không có điểm gọi tĩnh nào khớp"]
                c.decision = Decision(Q, [why] + extra)
        else:
            d = combine(decide(v, c.traffic_seen, use_e3=use_e3) for v in c.verifications)
            if c.tier1_status == STRONG and d.group != R:
                # Tầng 1 STRONG giữ nguyên; ghi lại mâu thuẫn để admin thấy
                d = Decision(R, ["Tầng 1: OBSERVED_STRONG"] + [f"lưu ý: {r}" for r in d.reasons],
                             d.flags + ["tier1_strong_kept"])
            c.decision = d
        if c.decision.group in (R, Q) and c.traffic_seen is False:
            c.never_observed = True
            c.note = never_observed_note(c.source, c.source_namespace, cluster)

    coverage = []
    for sc in scans:
        still = [q.site_id for q in open_q if q.service == sc.service and q.kind == Q_UNRESOLVED_SITE]
        coverage.append(service_coverage(sc.service, sc, still))
    ordered = sorted(cands.values(), key=lambda c: tuple("" if x is None else str(x) for x in c.key))
    return PipelineResult(config, ordered, questions, open_q, coverage)
