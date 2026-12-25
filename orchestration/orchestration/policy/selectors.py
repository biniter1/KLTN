"""Ngữ nghĩa selector + cổng của NetworkPolicy (networking.k8s.io/v1), đủ cho Impact Validator."""

from __future__ import annotations

from typing import Optional

TCP_LIKE = {"HTTP", "HTTPS", "HTTP2", "GRPC", "TCP", "TLS", "MONGO", "REDIS", "MYSQL", "POSTGRES"}
HBONE_PORT = 15008                      # Istio ambient: ztunnel chuyển traffic trong mesh qua cổng này


def l4(protocol: Optional[str]) -> str:
    p = (protocol or "TCP").upper()
    if p in ("UDP", "SCTP"):
        return p
    return "TCP"


class UnsupportedSelector(ValueError):
    pass


def match_selector(selector: Optional[dict], labels: dict) -> bool:
    """Selector rỗng `{}` khớp mọi thứ; `None` (vắng) do caller tự hiểu theo ngữ cảnh."""
    selector = selector or {}
    for k, v in (selector.get("matchLabels") or {}).items():
        if labels.get(k) != v:
            return False
    for e in selector.get("matchExpressions") or []:
        key, op, values = e.get("key"), e.get("operator"), e.get("values") or []
        if op == "In":
            ok = key in labels and labels[key] in values
        elif op == "NotIn":
            ok = key not in labels or labels[key] not in values
        elif op == "Exists":
            ok = key in labels
        elif op == "DoesNotExist":
            ok = key not in labels
        else:
            raise UnsupportedSelector(f"operator không hợp lệ: {op}")
        if not ok:
            return False
    return True


def port_matches(entries: Optional[list], protocol: str, port: Optional[int]) -> tuple[bool, bool]:
    """-> (khớp, có cổng TÊN không giải được). `ports` vắng/rỗng = mọi cổng."""
    if not entries:
        return True, False
    named = False
    for e in entries:
        if (e.get("protocol") or "TCP").upper() != protocol:
            continue
        p = e.get("port")
        if p is None:
            return True, named
        if isinstance(p, str) and not p.isdigit():
            named = True                       # cổng tên: cần containerPort, danh sách pod không có
            continue
        lo = int(p)
        hi = int(e.get("endPort") or lo)
        if port is not None and lo <= port <= hi:
            return True, named
    return False, named
