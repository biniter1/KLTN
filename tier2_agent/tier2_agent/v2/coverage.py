"""Cờ cho lưới an toàn (TIER2_AGENT_V2.md mục 7).

- service "mù": có phần không phân tích được, khuyến nghị không áp default-deny chặt
  cho egress của service đó ở đợt đầu;
- cạnh `never_observed`: được đề xuất giữ (R/Q) nhưng chưa từng thấy traffic — nếu bị
  chặn, Continuity Monitor đưa lên đầu hàng ngoại lệ; có CronJob thì kèm lịch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..static.k8s_targets import ClusterInfo
from ..static.scan import ServiceScan

BLIND_OPAQUE = "opaque_call_site"
BLIND_UNRESOLVED = "unresolved_after_agent"
BLIND_LANGUAGE = "unsupported_language"
BLIND_NO_SOURCE = "no_source"
BLIND_PARSE = "parse_error"
BLIND_DYNAMIC = "dynamic_import_or_dispatch"


@dataclass
class ServiceCoverage:
    service: str
    blind: bool
    reasons: list[str] = field(default_factory=list)
    details: list[str] = field(default_factory=list)
    recommendation: str = ""

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def service_coverage(service: str, scan: Optional[ServiceScan], still_unresolved: list[str]) -> ServiceCoverage:
    """`still_unresolved`: site_id của điểm gọi UNRESOLVED mà sau agent vẫn chưa có chứng cứ đạt."""
    reasons, details = [], []
    if scan is None:
        reasons.append(BLIND_NO_SOURCE)
        details.append("không có source")
    else:
        if scan.python_files == 0 and scan.other_source_files > 0:
            reasons.append(BLIND_LANGUAGE)
            details.append(f"{scan.other_source_files} file mã nguồn ngôn ngữ chưa hỗ trợ")
        elif scan.python_files == 0:
            reasons.append(BLIND_NO_SOURCE)
            details.append("thư mục source không có file Python")
        if scan.opaque:
            reasons.append(BLIND_OPAQUE)
            details += [f"{s.site_id}: {s.reason}" for s in scan.opaque]
        if still_unresolved:
            reasons.append(BLIND_UNRESOLVED)
            details += still_unresolved
        if scan.parse_errors:
            reasons.append(BLIND_PARSE)
            details += [f"{k}: {v}" for k, v in scan.parse_errors.items()]
        if scan.dynamic_markers:
            reasons.append(BLIND_DYNAMIC)
            details += scan.dynamic_markers
    blind = bool(reasons)
    rec = ("chưa áp default-deny chặt cho egress; áp chế độ chỉ ghi log trước và theo dõi Continuity Monitor"
           if blind else "có thể áp default-deny theo danh sách đã duyệt")
    return ServiceCoverage(service, blind, reasons, details, rec)


def never_observed_note(source: str, namespace: str, cluster: Optional[ClusterInfo]) -> str:
    if cluster is None:
        return "chưa từng quan sát traffic"
    jobs = cluster.cronjobs_for(source, namespace)
    if jobs:
        return "chưa từng quan sát traffic; CronJob " + ", ".join(f"`{j.name}` lịch `{j.schedule}`" for j in jobs)
    return "chưa từng quan sát traffic"
