"""Chạy lại 1 trial từ FILE dữ liệu đã đóng băng (trial-XX.json do 08_export_trial_data.py xuất),
không cần cụm/Prometheus (DASHBOARD_DESIGN.md mục 2b "nguồn snapshot").

Dùng khi: cụm đã xoá nhưng còn file export; nạp kết quả thật vào DB để dashboard hiển thị;
chạy lại Tầng 1 sau khi sửa code trên đúng dữ liệu cũ. Ghi ĐÚNG các bảng của Batch như 1
attempt thường (pipeline_run_log, traffic_series, collection_quality_log, config_evidence,
dependency_evidence), với `data_source = snapshot_file` + sha256 của file để truy vết.

Không bịa bước nào: Config Collector không chạy lại (file chỉ chứa KẾT QUẢ của nó) -> bước
`config_collector` ghi rõ `replayed_from_file`; Tầng 2 không chạy trong replay -> `skipped`.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import _paths  # noqa: F401
from .db import open_db
from .run_log import PipelineRunLog, StepFailed, StopRequested, next_attempt_id
from .traffic_store import insert_traffic_series


@dataclass
class ReplayOutcome:
    run_id: str
    attempt_id: str
    status: str
    error_message: Optional[str] = None
    tier1_status_counts: dict = field(default_factory=dict)
    stopped: bool = False


def replay_trial_file(db_path: Path, trial_file: Path, *, run_id: Optional[str] = None,
                      scoring_config=None) -> ReplayOutcome:
    from tier1 import storage as tier1_storage
    from tier1.config import EXPERIMENT_CONFIG
    from tier1.config_collector import store as collector_store
    from tier1.pipeline import run_tier1
    from tier1.trial_io import load_trial

    raw = Path(trial_file).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    loaded = load_trial(trial_file)
    trial = loaded.trial
    run_id = run_id or trial.trial_id

    conn = open_db(db_path)
    try:
        attempt_id = next_attempt_id(conn, run_id)
        log = PipelineRunLog(conn, run_id, attempt_id)
        outcome = ReplayOutcome(run_id, attempt_id, "RUNNING")
        log.record("trial", "RUNNING", detail={"data_source": "snapshot_file", "file": Path(trial_file).name,
                                               "sha256": digest, "export_format": loaded.export_format})
        try:
            with log.step("scenario_check") as ctx:
                ctx.detail.update(ground_truth_pairs=len(trial.ground_truth),
                                  labelled_pairs=len(loaded.labels), data_source="snapshot_file")

            with log.step("traffic_collector") as ctx:
                series = trial.traffic_series
                insert_traffic_series(conn, run_id, attempt_id, series, daily_counts=loaded.daily_counts,
                                      data_source="snapshot_file")
                port_sources = Counter(s.port_source for s in series)
                collector_store.insert_quality_log(conn, run_id, "traffic_collector", {
                    "series_total": len(series), "series_kept_for_trial": len(series),
                    "series_port_source": dict(port_sources),
                }, attempt_id=attempt_id)
                ctx.detail.update(series_total=len(series), series_kept=len(series),
                                  protocols=dict(Counter(s.protocol for s in series)), data_source="snapshot_file")

            with log.step("config_collector") as ctx:
                records = trial.config_evidence
                collector_store.insert_config_evidence(conn, attempt_id, records)
                collector_store.insert_quality_log(conn, run_id, "config_collector",
                                                   {"evidence_kept_for_trial": len(records)}, attempt_id=attempt_id)
                ctx.detail.update(evidence_total=len(records), evidence_kept=len(records), replayed_from_file=True,
                                  note="kết quả Config Collector lấy từ file export, không quét lại cụm")

            with log.step("tier1") as ctx:
                results = run_tier1(series, records, snapshot_id=attempt_id, conn=None,
                                    config=scoring_config or EXPERIMENT_CONFIG)
                tier1_storage.insert_results(conn, results, run_id=run_id, attempt_id=attempt_id)
                counts = Counter(r.dependency_status.value for r in results)
                outcome.tier1_status_counts = dict(counts)
                ctx.detail.update(edges=len(results), status_counts=dict(counts),
                                  escalated=sum(1 for r in results if r.escalate_to_tier2),
                                  needs_human_review=sum(1 for r in results if r.needs_human_review))

            with log.step("tier2") as ctx:
                ctx.detail.update(skipped=True, escalated=sum(1 for r in results if r.escalate_to_tier2),
                                  reason="replay từ file: Tầng 2 không chạy trong chế độ này")
        except StepFailed as exc:
            outcome.status = "FAILED"
            outcome.error_message = exc.message
            outcome.stopped = isinstance(exc.__cause__, StopRequested)
            log.record("trial", "FAILED", error_message=f"bước {exc.step} lỗi: {exc.message}",
                       detail={"failed_step": exc.step, "stopped": isinstance(exc.__cause__, StopRequested)})
            return outcome
        except StopRequested as exc:
            outcome.status = "FAILED"
            outcome.stopped = True
            outcome.error_message = str(exc)
            log.record("trial", "FAILED", error_message=str(exc), detail={"stopped": True})
            return outcome
        outcome.status = "SUCCESS"
        log.record("trial", "SUCCESS", detail={"tier1": outcome.tier1_status_counts, "data_source": "snapshot_file"})
        return outcome
    finally:
        conn.close()
