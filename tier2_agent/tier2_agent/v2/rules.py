"""Bảng luật R / Q / X (TIER2_AGENT_V2.md mục 6). Tất định, không LLM.

- R  đề xuất cho phép : E1–E4 đều PASS.
- Q  cần xem          : còn UNKNOWN, CANNOT_DETERMINE, chứng cứ bị bác, hoặc mâu thuẫn với traffic.
- X  đề xuất loại     : ĐỒ THỊ TĨNH khẳng định code chết VÀ không có traffic. Vẫn hiển thị cho
                        admin (ưu tiên thấp), không tự chặn.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional

from ..static.models import FAIL, PASS
from .verifier import Verification

R = "R"
Q = "Q"
X = "X"
_ORDER = {R: 0, Q: 1, X: 2}


@dataclass
class Decision:
    group: str
    reasons: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"group": self.group, "reasons": self.reasons, "flags": self.flags}


def decide(v: Optional[Verification], traffic_seen: Optional[bool], *, use_e3: bool = True) -> Decision:
    """Nhóm của 1 chứng cứ (từ máy quét hoặc từ agent).

    traffic_seen: True/False theo dữ liệu traffic có được, None nếu không có dữ liệu.
    use_e3=False là cấu hình B3 (tắt kiểm chuỗi gọi): không có R dựa trên E3, không có X.
    """
    if v is None:
        return Decision(Q, ["chưa có chứng cứ"])
    if v.e1.status == FAIL or v.e2.status == FAIL:
        bad = [f"{k}: {c.detail}" for k, c in v.checks().items() if k in ("E1", "E2") and c.status == FAIL]
        return Decision(Q, ["chứng cứ bị bác"] + bad, ["evidence_rejected"])
    if use_e3 and v.static_dead:
        if traffic_seen is False:
            return Decision(X, [f"code chết: {v.e3.detail}", "không có traffic trong cửa sổ"])
        if traffic_seen is True:
            return Decision(Q, [f"mâu thuẫn: có traffic nhưng đồ thị tĩnh báo code chết ({v.e3.detail})"],
                            ["traffic_contradicts_code"])
        return Decision(Q, [f"code chết theo đồ thị tĩnh nhưng chưa có dữ liệu traffic để xác nhận"])
    checks = {k: c for k, c in v.checks().items() if use_e3 or k != "E3"}
    not_pass = [f"{k} {c.status}: {c.detail}" for k, c in checks.items() if c.status != PASS]
    if not not_pass:
        return Decision(R, [f"{k}: {c.detail}" for k, c in checks.items()])
    return Decision(Q, not_pass)


def combine(decisions: Iterable[Decision]) -> Decision:
    """Nhóm của 1 cạnh từ nhiều chứng cứ: có R -> R; mọi chứng cứ X -> X; còn lại Q."""
    ds = list(decisions)
    if not ds:
        return Decision(Q, ["chưa có chứng cứ"])
    if any(d.group == R for d in ds):
        best = next(d for d in ds if d.group == R)
        return Decision(R, best.reasons, sorted({f for d in ds for f in d.flags}))
    if all(d.group == X for d in ds):
        return Decision(X, ds[0].reasons, sorted({f for d in ds for f in d.flags}))
    reasons = [r for d in ds if d.group == Q for r in d.reasons]
    return Decision(Q, reasons, sorted({f for d in ds for f in d.flags}))
