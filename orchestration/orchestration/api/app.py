"""API Server — 1 service, 3 vai trò, tách theo route (ORCHESTRATION_DESIGN.md mục 6).

    Lớp A (đọc):  GET /dependencies, /dependencies/{id}, /pipeline-runs, /pipeline-runs/{run_id},
                  /collection-quality, /agent-sessions/{id}, /agent-tool-call-log
    Lớp B:        GET /review-queue, /ops-alerts, /decisions;  POST /decisions
                  POST /agent-sessions/{id}/abort (nút manual abort của Tier 2, mục 9.1)
    Continuity:   POST /exceptions (khai báo ngoại lệ khẩn cấp), GET /exceptions[/{id}[/policy]],
                  GET /config-changes, GET /blocked-connections   (báo cáo mục 3.10.4-3.10.5)
    Gatekeeper:   POST /agent-tool-calls/{tool_name}
    Dashboard:    /ui (giao diện tĩnh, orchestration/web/), GET /overview, /agent-sessions,
                  /config-trace/{id}, /config-items, /config-extractions, /traffic-series   (10/12)
    Policy:       POST /policy/generate, POST /policy-impact-check, GET /policy/reports[/{id}[/yaml]]
                  (Policy Impact Validator, 26/12 — ghi policy_impact_reports qua policy/store.py)

Đọc dùng kết nối `mode=ro`; chỉ 4 đường ghi: human_decisions (decisions_store), log
gatekeeper (gatekeeper.log_tool_call), manual_abort_flag (qua `tier2_agent.storage`),
emergency_exceptions (exceptions_store). config_change_log/blocked_connection_log do
`orchestration.cli_continuity` ghi, API chỉ đọc.
Không có route nào ghi dependency_evidence/pipeline_run_log/bảng collector.

PoC: chưa có xác thực người dùng — `decided_by` do client tự khai (xem README).
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import _paths  # noqa: F401
from ..db import REASON_CODES, connect, connect_readonly, ensure_schema
from ..wiring import ONLINE_BOUTIQUE_SERVICES
from . import readers
from .decisions_store import insert_decision, migrate_decision_checks
from .exceptions import DEFAULT_MAX_TTL, ExceptionValidationError, render_policies, validate_declaration
from .exceptions_store import insert_exception
from .gatekeeper import Gatekeeper, GatekeeperRejection, PRSource, SlidingWindowRateLimiter
from . import ops_store
from .jobs import JobError, JobRunner
from .settings import DEFAULTS as SETTINGS_DEFAULTS, SettingsValidationError, describe as describe_settings, validate_settings
from .snapshots import SnapshotValidationError, store_snapshot_file, validate_trial_bytes
from .review import REASONS, DecisionValidationError, validate_decision


WEB_DIR = Path(__file__).resolve().parent.parent / "web"


class _EmptyPRSource:
    """Mặc định khi chưa cấu hình GitHub — trả rỗng thay vì lỗi (Tier 2 hiểu là "không có PR")."""

    def list_pull_requests(self, service: str) -> list[dict]:
        return []


@dataclass
class ApiSettings:
    db_path: Path
    allowed_services: frozenset = frozenset(ONLINE_BOUTIQUE_SERVICES)
    # Đích nhạy cảm cho HIGH_BLAST_RADIUS (MIGRATION_PLANNER_DESIGN.md mục 1.5: kube-system /
    # EXTERNAL — 2/3 tiêu chí, bỏ RBAC-đọc-Secret). scope=EXTERNAL xét riêng.
    sensitive_namespaces: frozenset = frozenset({"kube-system"})
    rate_limit_per_minute: int = 30
    admin_error_streak: int = 2           # = Tier2Config.max_consecutive_tool_errors
    pr_source: PRSource = field(default_factory=_EmptyPRSource)
    max_exception_ttl: timedelta = DEFAULT_MAX_TTL       # Bảng 3.9: hạn tối đa của ngoại lệ
    clock: Any = None                                    # test truyền hàm trả datetime cố định
    # Giai đoạn 2 (10/12): job runner + snapshot. data_dir mặc định = <thư mục DB>/kltn_data.
    data_dir: Optional[Path] = None
    enable_jobs: bool = True                             # runner chỉ chạy trong lifespan (TestClient không `with` -> tắt)
    job_command_builder: Any = None                      # test thay lệnh thật bằng lệnh giả
    # Policy Impact Validator (26/12): danh sách pod dịch selector <-> canonical_service.
    # Trên cụm thật: `kubectl get pods -A -o json > pods.json`. Request có thể gửi kèm thay thế.
    pod_inventory: tuple = ()
    pod_inventory_namespace: str = "default"


class JobIn(BaseModel):
    kind: str
    requested_by: str = Field(..., min_length=1)
    run_ids: list[str] = Field(default_factory=list)          # batch: mỗi trial 1 job
    snapshot_ids: list[str] = Field(default_factory=list)     # replay: mỗi snapshot 1 job
    params: dict[str, Any] = Field(default_factory=dict)      # tier2: dataset, src, manifests, mode, ...


class PolicyGenerateIn(BaseModel):
    requested_by: str = Field(..., min_length=1)
    run_id: Optional[str] = None                   # None = gộp mọi trial
    ambient: bool = False
    inventory: Optional[str] = None                # nội dung danh sách pod (bỏ trống = file cấu hình lúc khởi động)


class PolicyCheckIn(PolicyGenerateIn):
    policy_yaml: str = Field(..., min_length=1)


class ControlIn(BaseModel):
    requested_by: str = Field(..., min_length=1)
    reason: Optional[str] = None


class SettingsIn(BaseModel):
    settings: dict[str, Any]
    saved_by: str = Field(..., min_length=1)
    note: Optional[str] = None


class SnapshotIn(BaseModel):
    content: Any                                   # object JSON của file trial, hoặc chuỗi JSON
    uploaded_by: str = Field(..., min_length=1)
    filename: Optional[str] = None
    note: Optional[str] = None


class DecisionIn(BaseModel):
    reason_code: str = Field(..., description=f"1 trong {len(REASON_CODES)} reason_code")
    target_ref: dict[str, Any]
    decided_by: str = Field(..., min_length=1)
    action: str
    payload: dict[str, Any] = Field(default_factory=dict)


def create_app(settings: ApiSettings) -> FastAPI:
    boot = connect(settings.db_path)
    ensure_schema(boot)  # chỉ DDL — xem db.py
    migrate_decision_checks(boot)  # DB cũ: cập nhật CHECK reason_code/action, giữ nguyên dữ liệu
    boot.close()

    gatekeeper = Gatekeeper(settings.pr_source, settings.allowed_services,
                            SlidingWindowRateLimiter(settings.rate_limit_per_minute, 60.0))
    data_dir = Path(settings.data_dir) if settings.data_dir else Path(settings.db_path).resolve().parent / "kltn_data"
    runner = JobRunner(settings.db_path, data_dir,
                       **({"command_builder": settings.job_command_builder} if settings.job_command_builder else {}))

    @asynccontextmanager
    async def lifespan(_app):
        if settings.enable_jobs:
            runner.start()
        try:
            yield
        finally:
            runner.shutdown()

    app = FastAPI(title="KLTN Orchestration API", version="1.0", lifespan=lifespan,
                  description="Dashboard (đọc) + human review + gatekeeper Tier 2 — ORCHESTRATION_DESIGN.md mục 6")
    app.state.runner = runner

    def now() -> datetime:
        return settings.clock() if settings.clock else datetime.now(timezone.utc)

    @contextmanager
    def ro():
        conn = connect_readonly(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def rw():
        conn = connect(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------------ Lớp A
    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/dependencies")
    def dependencies(run_id: Optional[str] = None, status: Optional[str] = None, history: bool = False):
        with ro() as conn:
            if history:
                if not run_id:
                    raise HTTPException(400, "history=true cần run_id")
                return readers.dependency_history(conn, run_id)
            return readers.list_dependencies(conn, run_id=run_id, status=status)

    @app.get("/dependencies/{evidence_id}")
    def dependency(evidence_id: int):
        with ro() as conn:
            dep = readers.get_dependency(conn, evidence_id)
        if dep is None:
            raise HTTPException(404, "không có dependency_evidence với id này")
        return dep

    @app.get("/pipeline-runs")
    def pipeline_runs(run_id: Optional[str] = None):
        with ro() as conn:
            return readers.list_pipeline_runs(conn, run_id=run_id)

    @app.get("/pipeline-runs/{run_id}")
    def pipeline_run(run_id: str):
        with ro() as conn:
            attempts = readers.list_pipeline_runs(conn, run_id=run_id)
            if not attempts:
                raise HTTPException(404, f"chưa có attempt nào của {run_id}")
            return {"run_id": run_id, "attempts": attempts, "events": readers.pipeline_events(conn, run_id)}

    @app.get("/collection-quality")
    def collection_quality(run_id: Optional[str] = None, attempt_id: Optional[str] = None):
        with ro() as conn:
            return readers.list_collection_quality(conn, run_id=run_id, attempt_id=attempt_id)

    @app.get("/agent-sessions/{session_id}")
    def agent_session(session_id: str):
        with ro() as conn:
            session = readers.get_agent_session(conn, session_id)
        if session is None:
            raise HTTPException(404, "không có phiên Tier 2 này")
        return session

    @app.get("/agent-tool-call-log")
    def tool_call_log(limit: int = Query(200, ge=1, le=2000)):
        with ro() as conn:
            return readers.list_tool_call_log(conn, limit=limit)

    # ------------------------------------------------------------------ Lớp B
    @app.get("/review-queue")
    def review_queue(reason_code: Optional[str] = None, run_id: Optional[str] = None,
                     include_resolved: bool = False):
        if reason_code and reason_code not in REASONS:
            raise HTTPException(400, f"reason_code không hợp lệ: {reason_code}")
        with ro() as conn:
            return readers.review_queue(conn, sensitive_namespaces=settings.sensitive_namespaces,
                                        reason_code=reason_code, run_id=run_id, include_resolved=include_resolved,
                                        now=now())

    @app.get("/ops-alerts")
    def ops_alerts(include_resolved: bool = False):
        with ro() as conn:
            return readers.ops_alerts(conn, error_streak_threshold=settings.admin_error_streak,
                                      include_resolved=include_resolved)

    @app.get("/reason-codes")
    def reason_codes():
        return {code: {"target_kind": s.target_kind, "allowed_actions": sorted(s.actions), "source": s.source,
                       "urgency": s.urgency, "generated_by_review_queue": s.generated_now}
                for code, s in REASONS.items()}

    @app.get("/decisions")
    def decisions(identity_key: Optional[str] = None, run_id: Optional[str] = None,
                  reason_code: Optional[str] = None, resource: Optional[str] = None):
        with ro() as conn:
            return readers.list_decisions(conn, identity_key=identity_key, run_id=run_id,
                                          reason_code=reason_code, resource=resource)

    @app.post("/decisions", status_code=201)
    def post_decision(body: DecisionIn):
        try:
            target, payload = validate_decision(body.reason_code, body.action, body.target_ref, body.payload,
                                                now=now(), max_exception_ttl=settings.max_exception_ttl)
        except DecisionValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        with rw() as conn:
            # quyết định trên ngoại lệ phải trỏ tới ngoại lệ đã khai báo thật
            exc_ids = []
            if REASONS[body.reason_code].target_kind == "exception":
                exc_ids.append(body.target_ref["exception_id"].strip())
            if body.reason_code == "BLOCKED_CONNECTION" and body.action == "APPROVE":
                exc_ids.append(payload["exception_id"].strip())
            for exc_id in exc_ids:
                if conn.execute("SELECT 1 FROM emergency_exceptions WHERE exception_id = ?", (exc_id,)).fetchone() is None:
                    raise HTTPException(422, f"không có ngoại lệ khẩn cấp {exc_id} trong sổ đăng ký")
            return insert_decision(conn, reason_code=body.reason_code, target_ref=body.target_ref, target=target,
                                   decided_by=body.decided_by.strip(), action=body.action, payload=payload)

    @app.post("/agent-sessions/{session_id}/abort")
    def abort_session(session_id: str):
        """Bật `manual_abort_flag` — Brain đọc cờ này ở đầu mỗi vòng (TIER2_DESIGN.md mục 5, 9.1).
        Ghi qua chính `tier2_agent.storage.Storage` (SQL nằm ở code Tier 2)."""
        from tier2_agent.storage import Storage

        storage = Storage(str(settings.db_path))
        try:
            if storage.get_session(session_id) is None:
                raise HTTPException(404, "không có phiên Tier 2 này")
            storage.set_manual_abort(session_id, True)
        finally:
            storage.close()
        return {"tier2_session_id": session_id, "manual_abort_flag": True}

    # ------------------------------------------------------------------ Continuity Monitor
    @app.post("/exceptions", status_code=201)
    def post_exception(body: dict[str, Any] = Body(...)):
        """Khai báo ngoại lệ khẩn cấp (Bảng 3.9). Trả về bản ghi + 2 NetworkPolicy để người quản
        trị tự áp dụng — công cụ không ghi vào cụm."""
        moment = now()
        try:
            rec = validate_declaration(body, now=moment, max_ttl=settings.max_exception_ttl)
        except ExceptionValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        rec["created_at"] = moment.isoformat()
        with rw() as conn:
            row = insert_exception(conn, rec)
        return {**row, "status": "ACTIVE", "policies": render_policies(row)}

    @app.get("/exceptions")
    def exceptions(status: Optional[str] = None):
        with ro() as conn:
            return readers.list_exceptions(conn, now=now(), status=status)

    @app.get("/exceptions/{exception_id}")
    def exception(exception_id: str):
        with ro() as conn:
            exc = readers.get_exception(conn, exception_id, now=now())
        if exc is None:
            raise HTTPException(404, "không có ngoại lệ này")
        return exc

    @app.get("/exceptions/{exception_id}/policy", response_class=PlainTextResponse)
    def exception_policy(exception_id: str):
        import yaml

        with ro() as conn:
            exc = readers.get_exception(conn, exception_id, now=now())
        if exc is None:
            raise HTTPException(404, "không có ngoại lệ này")
        return yaml.safe_dump_all(exc["policies"], sort_keys=False, allow_unicode=True)

    # ------------------------------------------------------------------ Policy Impact Validator
    def _inventory(text: Optional[str]):
        from ..policy.inventory import load_inventory, parse_inventory
        try:
            if text and text.strip():
                return parse_inventory(text, default_namespace=settings.pod_inventory_namespace, source="gửi kèm request")
            if not settings.pod_inventory:
                raise HTTPException(422, "chưa có danh sách pod: khởi động API với --pod-inventory, hoặc dán nội dung "
                                         "`kubectl get pods -A -o json` vào ô danh sách pod")
            return load_inventory(settings.pod_inventory, default_namespace=settings.pod_inventory_namespace)
        except (OSError, ValueError) as exc:
            raise HTTPException(422, f"danh sách pod: {exc}") from exc

    def _store_report(body, origin, text, report, inv):
        from ..policy.store import insert_report
        with rw() as conn:
            return insert_report(conn, requested_by=body.requested_by, origin=origin, run_id=body.run_id,
                                 ambient=body.ambient, inventory_source=inv.source, inventory_digest=inv.digest,
                                 policy_yaml=text, report=report, now=now())

    @app.post("/policy/generate", status_code=201)
    def policy_generate(body: PolicyGenerateIn):
        from ..policy import service
        inv = _inventory(body.inventory)
        with ro() as conn:
            text, report = service.generate(conn, inv, run_id=body.run_id, ambient=body.ambient)
        rid = _store_report(body, "GENERATED", text, report, inv)
        return {"report_id": rid, "verdict": report["verdict"], "policy_yaml": text, "report": report}

    @app.post("/policy-impact-check", status_code=201)
    def policy_impact_check(body: PolicyCheckIn):
        from ..policy import service
        from ..policy.impact import PolicyParseError
        inv = _inventory(body.inventory)
        try:
            with ro() as conn:
                report = service.check(conn, inv, body.policy_yaml, run_id=body.run_id, ambient=body.ambient,
                                       default_namespace=settings.pod_inventory_namespace)
        except PolicyParseError as exc:
            raise HTTPException(422, str(exc)) from exc
        rid = _store_report(body, "SUBMITTED", body.policy_yaml, report, inv)
        return {"report_id": rid, "verdict": report["verdict"], "report": report}

    @app.get("/policy/reports")
    def policy_reports():
        with ro() as conn:
            return readers.list_policy_reports(conn)

    @app.get("/policy/reports/{report_id}")
    def policy_report(report_id: str):
        with ro() as conn:
            r = readers.get_policy_report(conn, report_id)
        if r is None:
            raise HTTPException(404, "không có report này")
        return r

    @app.get("/policy/reports/{report_id}/yaml", response_class=PlainTextResponse)
    def policy_report_yaml(report_id: str):
        with ro() as conn:
            r = readers.get_policy_report(conn, report_id)
        if r is None:
            raise HTTPException(404, "không có report này")
        return PlainTextResponse(r["policy_yaml"], headers={
            "Content-Disposition": f'attachment; filename="{report_id}.yaml"'})

    @app.get("/config-changes")
    def config_changes(unattributed_only: bool = False):
        with ro() as conn:
            return readers.list_config_changes(conn, now=now(), unattributed_only=unattributed_only)

    @app.get("/blocked-connections")
    def blocked_connections(flow_key: Optional[str] = None):
        with ro() as conn:
            if flow_key:
                return readers.blocked_flow_events(conn, flow_key)
            return readers.list_blocked_flows(conn)

    # ------------------------------------------------------------------ Dashboard (10/12)
    @app.get("/overview")
    def overview():
        with ro() as conn:
            return readers.overview(conn, now=now(), sensitive_namespaces=settings.sensitive_namespaces,
                                    error_streak_threshold=settings.admin_error_streak)

    @app.get("/agent-sessions")
    def agent_sessions(run_id: Optional[str] = None):
        with ro() as conn:
            return readers.list_agent_sessions(conn, run_id=run_id)

    # Tầng 2 v2 (26/12): kết quả nạp bằng cli_tier2_import — chỉ đọc
    @app.get("/tier2/runs")
    def tier2_runs(dataset: Optional[str] = None, trial_id: Optional[str] = None):
        with ro() as conn:
            return readers.list_tier2_runs(conn, dataset=dataset, trial_id=trial_id)

    @app.get("/tier2/run")
    def tier2_run(run_key: str):
        with ro() as conn:
            run = readers.get_tier2_run(conn, run_key)
        if run is None:
            raise HTTPException(404, "không có lần chạy Tầng 2 này")
        return run

    @app.get("/tier2/edge")
    def tier2_edge(trial_id: str, source: str, destination: str):
        with ro() as conn:
            return readers.tier2_for_edge(conn, trial_id, source, destination)

    @app.get("/config-trace/{evidence_id}")
    def config_trace(evidence_id: int):
        with ro() as conn:
            trace = readers.config_trace(conn, evidence_id)
        if trace is None:
            raise HTTPException(404, "không có dependency_evidence với id này")
        return trace

    @app.get("/config-items")
    def config_items(attempt_id: str, funnel_status: Optional[str] = None):
        with ro() as conn:
            return readers.list_config_items(conn, attempt_id, funnel_status=funnel_status)

    @app.get("/config-extractions")
    def config_extractions(attempt_id: str, validation_status: Optional[str] = None):
        with ro() as conn:
            return readers.list_config_extractions(conn, attempt_id, validation_status=validation_status)

    @app.get("/traffic-series")
    def traffic_series(run_id: Optional[str] = None, attempt_id: Optional[str] = None,
                       identity_key: Optional[str] = None, include_dropped: bool = False):
        if not run_id and not attempt_id:
            raise HTTPException(400, "cần run_id hoặc attempt_id")
        with ro() as conn:
            return readers.list_traffic_series(conn, run_id=run_id, attempt_id=attempt_id,
                                               identity_key=identity_key, include_dropped=include_dropped)

    # ------------------------------------------------------------------ Điều khiển vận hành (giai đoạn 2)
    @app.get("/settings")
    def get_settings():
        with ro() as conn:
            cur = readers.current_settings(conn)
            history = readers.settings_history(conn)
        return {"current": cur, "defaults": SETTINGS_DEFAULTS, "fields": describe_settings(), "history": history}

    @app.post("/settings", status_code=201)
    def post_settings(body: SettingsIn):
        try:
            clean = validate_settings(body.settings)
        except SettingsValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        with rw() as conn:
            version = ops_store.insert_settings(conn, clean, body.saved_by.strip(), body.note)
        return {"version": version, "settings": clean}

    @app.get("/settings/check-prometheus")
    def check_prometheus(url: Optional[str] = None):
        import json as _json
        import urllib.parse
        import urllib.request

        if not url:
            with ro() as conn:
                cur = readers.current_settings(conn)
            url = (cur or {}).get("settings", {}).get("prometheus_url") or SETTINGS_DEFAULTS["prometheus_url"]
        target = url.rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": "up"})
        started = datetime.now(timezone.utc)
        try:
            with urllib.request.urlopen(target, timeout=5) as resp:  # noqa: S310 — URL do người vận hành nhập
                data = _json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "url": url, "error": f"{type(exc).__name__}: {exc}"}
        result = data.get("data", {}).get("result", [])
        down = [r["metric"].get("job", "?") for r in result if r.get("value", [None, "0"])[1] == "0"]
        return {"ok": data.get("status") == "success", "url": url, "targets": len(result), "targets_down": down,
                "latency_ms": round((datetime.now(timezone.utc) - started).total_seconds() * 1000)}

    @app.get("/jobs")
    def jobs(limit: int = Query(200, ge=1, le=1000)):
        with ro() as conn:
            return readers.list_jobs(conn, limit=limit)

    @app.get("/jobs/{job_id}")
    def job(job_id: str):
        with ro() as conn:
            found = next((j for j in readers.list_jobs(conn, limit=100000) if j["job_id"] == job_id), None)
        if found is None:
            raise HTTPException(404, "không có job này")
        return found

    @app.get("/jobs/{job_id}/log", response_class=PlainTextResponse)
    def job_log(job_id: str, tail: int = Query(400, ge=1, le=20000)):
        if not job_id.replace("_", "").isalnum():
            raise HTTPException(400, "job_id không hợp lệ")
        path = data_dir / "jobs" / job_id / "output.log"
        if not path.exists():
            return ""
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-tail:])

    @app.post("/jobs", status_code=201)
    def post_jobs(body: JobIn):
        created = []
        with ro() as conn:
            cur = readers.current_settings(conn)
            snaps = {sid: readers.get_snapshot(conn, sid) for sid in body.snapshot_ids}
        version = cur["version"] if cur else None
        try:
            if body.kind == "batch":
                if not body.run_ids:
                    raise JobError("chọn ít nhất 1 trial")
                for rid in body.run_ids:
                    created.append(runner.submit("batch", requested_by=body.requested_by, run_id=rid,
                                                 settings_version=version))
            elif body.kind == "replay":
                if not body.snapshot_ids:
                    raise JobError("chọn ít nhất 1 snapshot")
                for sid, snap in snaps.items():
                    if snap is None:
                        raise JobError(f"không có snapshot {sid}")
                    created.append(runner.submit("replay", requested_by=body.requested_by, run_id=snap["trial_id"],
                                                 params={"snapshot_id": sid, "file_path": snap["file_path"]}))
            elif body.kind == "export":
                created.append(runner.submit("export", requested_by=body.requested_by, settings_version=version))
            elif body.kind == "tier2":
                created.append(runner.submit("tier2", requested_by=body.requested_by,
                                             run_id=body.params.get("dataset"), params=body.params))
            else:
                raise JobError("kind phải là batch, replay, export hoặc tier2")
        except JobError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"job_ids": created}

    def _control(job_id: str, action: str, body: ControlIn):
        try:
            return {"job_id": job_id, "result": runner.control(job_id, action, body.requested_by.strip(), body.reason)}
        except KeyError as exc:
            raise HTTPException(404, "không có job này") from exc
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/jobs/{job_id}/cancel")
    def cancel_job(job_id: str, body: ControlIn):
        return _control(job_id, "cancel", body)

    @app.post("/jobs/{job_id}/stop")
    def stop_job(job_id: str, body: ControlIn):
        return _control(job_id, "stop", body)

    @app.post("/jobs/{job_id}/kill")
    def kill_job(job_id: str, body: ControlIn):
        return _control(job_id, "kill", body)

    @app.get("/snapshots")
    def snapshots():
        with ro() as conn:
            return readers.list_snapshots(conn)

    @app.post("/snapshots", status_code=201)
    def post_snapshot(body: SnapshotIn):
        import json as _json

        raw = body.content.encode("utf-8") if isinstance(body.content, str) else \
            _json.dumps(body.content, ensure_ascii=False).encode("utf-8")
        try:
            summary = validate_trial_bytes(raw)
        except SnapshotValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        snap_id, path, digest = store_snapshot_file(raw, data_dir)
        with rw() as conn:
            existing = readers.get_snapshot(conn, snap_id)
            if existing:
                return {**existing, "duplicate": True}
            rec = ops_store.insert_snapshot(conn, {**summary, "snapshot_id": snap_id, "origin": "USER_UPLOADED",
                                                   "file_path": str(path), "sha256": digest, "size_bytes": len(raw),
                                                   "created_by": body.uploaded_by.strip(),
                                                   "note": body.note or body.filename})
        return {**rec, "duplicate": False}

    @app.get("/snapshots/{snapshot_id}/file")
    def snapshot_file(snapshot_id: str):
        from fastapi.responses import FileResponse

        with ro() as conn:
            snap = readers.get_snapshot(conn, snapshot_id)
        if snap is None or not Path(snap["file_path"]).exists():
            raise HTTPException(404, "không có snapshot này")
        return FileResponse(snap["file_path"], media_type="application/json", filename=f"{snap['trial_id']}.json")

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/ui/")

    if WEB_DIR.is_dir():
        app.mount("/ui", StaticFiles(directory=WEB_DIR, html=True), name="ui")

    # ------------------------------------------------------------------ Gatekeeper
    @app.post("/agent-tool-calls/{tool_name}")
    def agent_tool_call(tool_name: str, request: Request, body: Any = Body(None)):
        caller = request.headers.get("x-tier2-session") or (request.client.host if request.client else None)
        with rw() as conn:
            try:
                return gatekeeper.handle(conn, tool_name, body, caller)
            except GatekeeperRejection as rej:
                return JSONResponse(status_code=rej.http_status, content={"status": rej.status, "reason": rej.reason})

    return app


def settings_from_env() -> ApiSettings:  # pragma: no cover - đọc env của máy chạy thật
    from .gatekeeper import GitHubPRSource

    pr_source: PRSource = _EmptyPRSource()
    repo = os.environ.get("KLTN_PR_REPO", "GoogleCloudPlatform/microservices-demo")
    if os.environ.get("KLTN_PR_SOURCE", "github") == "github":
        pr_source = GitHubPRSource(repo, token=os.environ.get("GITHUB_TOKEN"))
    return ApiSettings(
        db_path=Path(os.environ.get("KLTN_DB", "kltn.sqlite3")),
        rate_limit_per_minute=int(os.environ.get("KLTN_GATEKEEPER_RPM", "30")),
        pr_source=pr_source,
        data_dir=Path(os.environ["KLTN_DATA_DIR"]) if os.environ.get("KLTN_DATA_DIR") else None,
        pod_inventory=tuple(p for p in os.environ.get("KLTN_POD_INVENTORY", "").split(os.pathsep) if p),
        pod_inventory_namespace=os.environ.get("KLTN_POD_INVENTORY_NS", "default"),
    )
