"""Cấu hình vận hành (DASHBOARD_DESIGN.md mục 2b, 7.4) — THUẦN, không I/O.

Chỉ có tham số mà `cli_batch` / `08_export_trial_data.py` thật sự nhận: không có công tắc nào
trên giao diện mà code chạy bên dưới bỏ qua. Mỗi lần lưu = 1 phiên bản mới
(`orchestration_settings`), job chốt phiên bản lúc xếp hàng.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

_DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")

# tên -> (kiểu, mặc định, mô tả ngắn cho giao diện, cờ CLI tương ứng)
FIELDS: dict[str, tuple[str, Any, str, str]] = {
    "prometheus_url": ("url", "http://localhost:9090", "URL Prometheus (hoặc vmauth …/select/0/prometheus)", "--prometheus-url"),
    "metrics_backend": ("enum:prometheus|victoriametrics", "prometheus", "Loại backend metrics", "--metrics-backend"),
    "logs_url": ("url?", None, "VictoriaLogs để đọc access log ztunnel (bỏ trống nếu không dùng)", "--logs-url"),
    "namespace": ("dns", "shared-eval", "Namespace dùng chung của các trial", "--namespace / --shared-namespace"),
    "window_days": ("int:1:30", 7, "Số ngày của cửa sổ quan sát", "--window-days"),
    "end_time": ("iso?", None, "Mốc cuối cửa sổ (UTC); bỏ trống = thời điểm chạy", "--end-time"),
    "ground_truth_dir": ("path", "../infra/ground_truth_synth", "Thư mục ground truth", "--ground-truth-dir"),
    "owner_map": ("path?", None, "owner_map.json (hạ tầng dùng chung kiểu cũ)", "--owner-map"),
    "synth_manifest": ("path?", "../infra/synth_meta/manifest.json", "manifest.json của đợt dữ liệu mới (chỉ cho export)", "--synth-manifest"),
    "kubeconfig": ("path?", None, "kubeconfig; bỏ trống = context đang dùng", "--kubeconfig"),
    "skip_tier2": ("bool", True, "Bỏ qua Tầng 2", "--skip-tier2"),
    "source_root": ("path?", None, "Mã nguồn cho Tầng 2 đọc", "--source-root"),
    "api_server": ("url", "http://localhost:8080", "API Server cho gatekeeper Tầng 2", "--api-server"),
    "stateful": ("bool", False, "Tầng 1 dùng lịch sử của chính trial (hysteresis)", "--stateful"),
    "fail_on_scrape_gap": ("bool", False, "Huỷ lần chạy khi Prometheus có scrape gap", "--fail-on-scrape-gap"),
    "image_config": ("bool", False, "Đọc ENV/CMD của image qua crane", "--image-config"),
    "allow_short_window": ("bool", False, "Cho chạy khi chưa đủ số ngày (chỉ để thử)", "--allow-short-window"),
}

DEFAULTS = {k: v[1] for k, v in FIELDS.items()}


class SettingsValidationError(ValueError):
    pass


def _check(name: str, kind: str, value: Any) -> Any:
    optional = kind.endswith("?")
    base = kind.rstrip("?")
    if value is None or (isinstance(value, str) and not value.strip()):
        if optional:
            return None
        raise SettingsValidationError(f"{name} là bắt buộc")
    if base == "bool":
        if not isinstance(value, bool):
            raise SettingsValidationError(f"{name} phải là true/false")
        return value
    if base.startswith("int"):
        _, lo, hi = base.split(":")
        if not isinstance(value, int) or isinstance(value, bool) or not int(lo) <= value <= int(hi):
            raise SettingsValidationError(f"{name} phải là số nguyên {lo}–{hi}")
        return value
    if not isinstance(value, str):
        raise SettingsValidationError(f"{name} phải là chuỗi")
    value = value.strip()
    if base == "url":
        u = urlparse(value)
        if u.scheme not in ("http", "https") or not u.netloc:
            raise SettingsValidationError(f"{name} phải là URL http(s)")
    elif base == "dns":
        if not _DNS_LABEL.match(value):
            raise SettingsValidationError(f"{name} không phải tên namespace hợp lệ")
    elif base == "iso":
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise SettingsValidationError(f"{name} phải là thời gian ISO 8601") from exc
    elif base.startswith("enum:"):
        allowed = base.split(":", 1)[1].split("|")
        if value not in allowed:
            raise SettingsValidationError(f"{name} phải là 1 trong {allowed}")
    elif base == "path":
        if "\n" in value or "\x00" in value:
            raise SettingsValidationError(f"{name} không phải đường dẫn hợp lệ")
    return value


def validate_settings(body: dict) -> dict:
    """Trả bộ cấu hình ĐẦY ĐỦ (trường thiếu lấy mặc định). Trường lạ -> lỗi (không âm thầm bỏ)."""
    if not isinstance(body, dict):
        raise SettingsValidationError("cấu hình phải là object")
    unknown = set(body) - set(FIELDS)
    if unknown:
        raise SettingsValidationError(f"không có tham số: {sorted(unknown)}")
    out = {}
    for name, (kind, default, _desc, _flag) in FIELDS.items():
        out[name] = _check(name, kind, body.get(name, default))
    if not out["skip_tier2"] and not out["source_root"]:
        raise SettingsValidationError("chạy Tầng 2 cần source_root (hoặc bật skip_tier2)")
    return out


def describe() -> list[dict]:
    return [{"name": k, "type": v[0], "default": v[1], "label": v[2], "cli_flag": v[3]} for k, v in FIELDS.items()]
