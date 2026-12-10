"""Snapshot = 1 file trial JSON đúng định dạng `08_export_trial_data.py` (DASHBOARD_DESIGN.md mục 7.4).

Tải lên: kiểm cấu trúc bằng CHÍNH bộ đọc của Tầng 1 (`tier1.trial_io`) — đọc được thì Tầng 1 chạy
được — rồi lưu bản JSON chuẩn hoá theo hash (nội dung trùng = cùng 1 snapshot). Chỉ nhận dữ liệu JSON, không
chạy code nào trong file. File không hợp lệ bị từ chối kèm lý do, không lưu.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

MAX_BYTES = 64 * 1024 * 1024
_TRIAL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class SnapshotValidationError(ValueError):
    pass


def validate_trial_bytes(raw: bytes) -> dict:
    """Trả tóm tắt (trial_id, số series, số bằng chứng config...). Lỗi -> SnapshotValidationError."""
    from tier1.trial_io import config_from_dict, series_from_dict

    if len(raw) > MAX_BYTES:
        raise SnapshotValidationError(f"file quá lớn ({len(raw) // (1024 * 1024)} MB > 64 MB)")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SnapshotValidationError(f"không phải JSON UTF-8 hợp lệ: {exc}") from exc
    if not isinstance(data, dict):
        raise SnapshotValidationError("gốc file phải là object")
    missing = [k for k in ("trial_id", "traffic_series", "config_evidence", "ground_truth") if k not in data]
    if missing:
        raise SnapshotValidationError(f"thiếu trường bắt buộc: {missing}")
    trial_id = data["trial_id"]
    if not isinstance(trial_id, str) or not _TRIAL_ID.match(trial_id):
        raise SnapshotValidationError("trial_id phải là chuỗi chữ/số/._- (tối đa 64 ký tự)")
    if not isinstance(data["traffic_series"], list) or not isinstance(data["config_evidence"], list):
        raise SnapshotValidationError("traffic_series và config_evidence phải là danh sách")
    if not isinstance(data["ground_truth"], (dict, list)):
        raise SnapshotValidationError("ground_truth phải là object hoặc danh sách")
    for i, s in enumerate(data["traffic_series"]):
        try:
            series_from_dict(s)
        except Exception as exc:  # noqa: BLE001 — mọi lỗi đọc đều là lỗi định dạng
            raise SnapshotValidationError(f"traffic_series[{i}] sai định dạng: {exc}") from exc
    for i, c in enumerate(data["config_evidence"]):
        try:
            config_from_dict(c)
        except Exception as exc:  # noqa: BLE001
            raise SnapshotValidationError(f"config_evidence[{i}] sai định dạng: {exc}") from exc
    daily = data.get("series_daily_counts")
    if daily is not None and (not isinstance(daily, list) or len(daily) != len(data["traffic_series"])):
        raise SnapshotValidationError("series_daily_counts phải cùng độ dài với traffic_series")
    return {"trial_id": trial_id, "series_count": len(data["traffic_series"]),
            "config_count": len(data["config_evidence"]),
            "labelled_pairs": len(data.get("ground_truth_labels") or {}),
            "export_format": int(data.get("export_format", 1))}


def store_snapshot_file(raw: bytes, data_dir: Path) -> tuple[str, Path, str]:
    """Lưu file theo hash của JSON CHUẨN HOÁ (khoá sắp xếp, không khoảng trắng) — cùng nội dung
    thì cùng 1 snapshot dù tải lên dạng object hay dạng file nguyên văn. Trả (id, đường dẫn, sha256)."""
    raw = json.dumps(json.loads(raw.decode("utf-8")), ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    folder = Path(data_dir) / "snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{digest[:16]}.json"
    if not path.exists():
        path.write_bytes(raw)
    return f"snap_{digest[:12]}", path, digest
