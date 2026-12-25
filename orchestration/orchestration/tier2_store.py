"""Ghi kết quả Tầng 2 v2 vào `tier2_runs`, `tier2_evidence`, `tier2_call_sites` — module DUY NHẤT
được ghi 3 bảng này (tests/test_write_boundaries.py). Chỉ thêm: một lần chạy đã nạp thì không
nạp đè; muốn nạp lại thì dùng run_key khác.

Nguồn là thư mục kết quả của `tier2_agent.v2.run`: `result_<cấu hình>_rep<n>.json`,
`answers_rep<n>.jsonl` (câu trả lời của tác nhân) và `questions.json`. Không suy thêm gì:
mỗi dòng lưu đúng những gì lần chạy đã ghi.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .run_log import utc_now_iso

AGENT_CONFIGS = {"B3", "B4"}
_RESULT_RE = re.compile(r"^result_(B\d)_rep(\d+)\.json$")
_TRACE_OUTPUT_MAX = 600


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_answers(path: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            out[rec["question_id"]] = rec   # bản ghi sau (chạy tiếp) thắng bản ghi lỗi trước
    return out


def _trace(tool_calls: list) -> list[dict]:
    out = []
    for t in tool_calls or []:
        text = str(t.get("output", ""))
        out.append({"name": t.get("name"), "input": t.get("input"), "error": bool(t.get("error")),
                    "blocked": bool(t.get("blocked")),
                    "output": text if len(text) <= _TRACE_OUTPUT_MAX else text[:_TRACE_OUTPUT_MAX] + " …"})
    return out


def _split_site(site_id: str) -> tuple[str, str, int]:
    service, rest = site_id.split(":", 1)
    file, line = rest.rsplit(":", 1)
    return service, file, int(line)


@dataclass
class ImportOutcome:
    imported: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def import_run_dir(conn: sqlite3.Connection, run_dir: Path, *, dataset: str, trial_id: Optional[str] = None,
                   model: Optional[str] = None, imported_by: str = "cli", configs: Optional[set] = None) -> ImportOutcome:
    run_dir = Path(run_dir)
    questions_path = run_dir / "questions.json"
    questions = json.loads(questions_path.read_text(encoding="utf-8")) if questions_path.exists() else []
    out = ImportOutcome()
    for path in sorted(run_dir.iterdir()):
        m = _RESULT_RE.match(path.name)
        if not m or (configs and m.group(1) not in configs):
            continue
        config, rep = m.group(1), int(m.group(2))
        run_key = f"{dataset}/{trial_id or '-'}/{config}/rep{rep}"
        if conn.execute("SELECT 1 FROM tier2_runs WHERE run_key = ?", (run_key,)).fetchone():
            out.skipped.append(run_key)
            continue
        result = json.loads(path.read_text(encoding="utf-8"))
        uses_agent = config in AGENT_CONFIGS
        answers_path = run_dir / f"answers_rep{rep}.jsonl"
        answers = _load_answers(answers_path) if uses_agent else {}
        files = {path.name: _sha256(path)}
        if questions_path.exists():
            files[questions_path.name] = _sha256(questions_path)
        if answers:
            files[answers_path.name] = _sha256(answers_path)
        tokens_in = sum(int(a.get("input_tokens") or 0) for a in answers.values())
        tokens_out = sum(int(a.get("output_tokens") or 0) for a in answers.values())
        conn.execute("BEGIN")
        try:
            conn.execute(
                "INSERT INTO tier2_runs (run_key, dataset, trial_id, config, rep, model, group_counts, coverage, "
                "open_questions, input_tokens, output_tokens, source_files, imported_by, imported_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_key, dataset, trial_id, config, rep, model if uses_agent else None, _j(result.get("groups", {})),
                 _j(result.get("coverage", [])), _j(result.get("open_questions", [])), tokens_in, tokens_out,
                 _j(files), imported_by, utc_now_iso()))
            conn.executemany(
                "INSERT INTO tier2_evidence (run_key, source, source_namespace, destination, destination_namespace, "
                "port, protocol, origins, tier1_status, traffic_seen, grp, reasons, flags, never_observed, verifications) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(run_key, c["source"], c.get("source_namespace"), c["destination"], c.get("destination_namespace"),
                  c.get("port"), c.get("protocol"), _j(c.get("origins", [])), c.get("tier1_status"),
                  None if c.get("traffic_seen") is None else int(bool(c["traffic_seen"])),
                  c["decision"]["group"], _j(c["decision"].get("reasons", [])), _j(c["decision"].get("flags", [])),
                  int(bool(c.get("never_observed"))), _j(c.get("verifications", [])))
                 for c in result.get("candidates", [])])
            sites: dict[str, tuple] = {}
            for q in (questions if config != "B0" else []):   # B0 = chỉ Tầng 1, không quét mã
                if q.get("kind") != "UNRESOLVED_SITE" or not q.get("site_id"):
                    continue
                a = answers.get(q["question_id"], {})
                sites[q["site_id"]] = (run_key, q["site_id"], q["service"], q["file"], int(q["line"]), "UNRESOLVED",
                                       q["question_id"], q.get("hint"), a.get("stop_reason"),
                                       len(a.get("tool_calls") or []) if a else None, a.get("input_tokens"),
                                       a.get("output_tokens"), _j(a.get("evidences") or []), _j(_trace(a.get("tool_calls"))))
            for c in result.get("candidates", []):
                for v in c.get("verifications", []):
                    if v.get("source") != "static":
                        continue
                    for sid in v.get("site_ids") or []:
                        if sid not in sites:
                            service, file, line = _split_site(sid)
                            sites[sid] = (run_key, sid, service, file, line, "RESOLVED", None, None, None, None,
                                          None, None, "[]", "[]")
            for cov in result.get("coverage", []):
                if "dynamic_import_or_dispatch" not in (cov.get("reasons") or []):
                    continue
                for detail in cov.get("details") or []:
                    mm = re.match(r"^(\S+?):(\d+)\s", detail)
                    if mm:
                        sid = f"{cov['service']}:{mm.group(1)}:{mm.group(2)}"
                        sites.setdefault(sid, (run_key, sid, cov["service"], mm.group(1), int(mm.group(2)), "OPAQUE",
                                               None, detail, None, None, None, None, "[]", "[]"))
            conn.executemany(
                "INSERT INTO tier2_call_sites (run_key, site_id, service, file, line, status, question_id, hint, "
                "stop_reason, tool_calls, input_tokens, output_tokens, evidences, tool_trace) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", list(sites.values()))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        out.imported.append(run_key)
    return out
