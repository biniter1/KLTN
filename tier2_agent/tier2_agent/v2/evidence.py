"""Câu hỏi cho agent và chứng cứ có cấu trúc (TIER2_AGENT_V2.md mục 4.1, 4.3).

Chiều cạnh cố định theo cấu tạo: nguồn luôn là `Question.service`; agent chỉ trả lời
"đích là gì" và "có chạy được không". Chứng cứ không có trường độ tin cậy do LLM tự chấm.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from jsonschema import Draft202012Validator

CALLS = "CALLS"
NO_CALL = "NO_CALL"
CANNOT_DETERMINE = "CANNOT_DETERMINE"
VERDICTS = (CALLS, NO_CALL, CANNOT_DETERMINE)

Q_UNRESOLVED_SITE = "UNRESOLVED_SITE"   # điểm gọi máy quét không phân giải được đích
Q_EDGE_CHECK = "EDGE_CHECK"             # cạnh WEAK/hàng đợi của Tầng 1 không có điểm gọi tĩnh nào khớp


@dataclass(frozen=True)
class Question:
    question_id: str
    service: str
    namespace: str
    kind: str
    site_id: Optional[str] = None          # Q_UNRESOLVED_SITE
    file: Optional[str] = None
    line: Optional[int] = None
    destination: Optional[str] = None      # Q_EDGE_CHECK
    port: Optional[int] = None
    protocol: Optional[str] = None
    hint: str = ""                         # lý do máy quét bó tay

    def prompt(self) -> str:
        if self.kind == Q_UNRESOLVED_SITE:
            return (f"Trong service `{self.service}`, lời gọi mạng ở `{self.file}:{self.line}` đi tới đâu "
                    f"(service, cổng), và có chạy được từ một điểm vào không? Máy quét dừng ở: {self.hint}.")
        return (f"Service `{self.service}` có code gọi tới `{self.destination}:{self.port}` ({self.protocol}) "
                f"không? Nếu có, chỉ ra điểm gọi và chuỗi gọi từ điểm vào.")

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None} | {"prompt": self.prompt()}


@dataclass(frozen=True)
class Step:
    file: str
    line: int
    quote: str
    symbol: Optional[str] = None


@dataclass(frozen=True)
class ConfigStep:
    config: str          # vd "env:PAY_URL"
    value_host: str      # host trong giá trị (không bao giờ là giá trị Secret)


@dataclass
class Evidence:
    question_id: str
    verdict: str
    destination_service: Optional[str] = None
    destination_namespace: Optional[str] = None
    port: Optional[int] = None
    protocol: Optional[str] = None
    call_site: Optional[tuple[str, int]] = None
    chain: list[Step] = field(default_factory=list)
    address_trace: list[Step | ConfigStep] = field(default_factory=list)
    note: str = ""

    def quotes(self) -> list[Step]:
        return list(self.chain) + [s for s in self.address_trace if isinstance(s, Step)]

    def to_dict(self) -> dict:
        return {
            "question_id": self.question_id,
            "verdict": self.verdict,
            "destination": None if self.destination_service is None else {
                "service": self.destination_service, "namespace": self.destination_namespace,
                "port": self.port, "protocol": self.protocol},
            "call_site": None if self.call_site is None else {"file": self.call_site[0], "line": self.call_site[1]},
            "chain": [s.__dict__ for s in self.chain],
            "address_trace": [s.__dict__ for s in self.address_trace],
            "note": self.note,
        }


_STEP = {
    "type": "object",
    "required": ["file", "line", "quote"],
    "properties": {"file": {"type": "string", "minLength": 1, "maxLength": 300},
                   "line": {"type": "integer", "minimum": 1},
                   "quote": {"type": "string", "minLength": 1, "maxLength": 400},
                   "symbol": {"type": "string", "maxLength": 200}},
    "additionalProperties": False,
}
_CONFIG_STEP = {
    "type": "object",
    "required": ["config", "value_host"],
    "properties": {"config": {"type": "string", "pattern": "^(env|configmap):", "maxLength": 200},
                   "value_host": {"type": "string", "minLength": 1, "maxLength": 255}},
    "additionalProperties": False,
}
EVIDENCE_SCHEMA = {
    "type": "object",
    "required": ["question_id", "verdict"],
    "properties": {
        "question_id": {"type": "string"},
        "verdict": {"enum": list(VERDICTS)},
        "destination": {"type": ["object", "null"],
                        "required": ["service", "port", "protocol"],
                        "properties": {"service": {"type": "string", "minLength": 1},
                                       "namespace": {"type": ["string", "null"]},
                                       "port": {"type": ["integer", "null"], "minimum": 1, "maximum": 65535},
                                       "protocol": {"enum": ["HTTP", "GRPC", "TCP"]}},
                        "additionalProperties": False},
        "call_site": {"type": ["object", "null"], "required": ["file", "line"],
                      "properties": {"file": {"type": "string"}, "line": {"type": "integer", "minimum": 1}},
                      "additionalProperties": False},
        "chain": {"type": "array", "maxItems": 20, "items": _STEP},
        "address_trace": {"type": "array", "maxItems": 20, "items": {"oneOf": [_STEP, _CONFIG_STEP]}},
        "note": {"type": "string", "maxLength": 1000},
    },
    "additionalProperties": False,
    "allOf": [{"if": {"properties": {"verdict": {"const": CALLS}}},
               "then": {"required": ["destination", "call_site", "chain"],
                        "properties": {"chain": {"minItems": 1}}}}],
}
_VALIDATOR = Draft202012Validator(EVIDENCE_SCHEMA)


class EvidenceSchemaError(ValueError):
    pass


def evidence_from_dict(raw: dict) -> Evidence:
    errors = sorted(_VALIDATOR.iter_errors(raw), key=lambda e: list(e.path))
    if errors:
        e = errors[0]
        raise EvidenceSchemaError(f"{'/'.join(map(str, e.path)) or '<gốc>'}: {e.message}")
    dest = raw.get("destination") or {}
    cs = raw.get("call_site")
    return Evidence(
        question_id=raw["question_id"],
        verdict=raw["verdict"],
        destination_service=dest.get("service"),
        destination_namespace=dest.get("namespace"),
        port=dest.get("port"),
        protocol=dest.get("protocol"),
        call_site=(cs["file"], cs["line"]) if cs else None,
        chain=[Step(**s) for s in raw.get("chain") or []],
        address_trace=[ConfigStep(**s) if "config" in s else Step(**s) for s in raw.get("address_trace") or []],
        note=raw.get("note", ""),
    )
