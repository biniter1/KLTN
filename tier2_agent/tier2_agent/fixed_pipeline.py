"""
Tầng 2 phương án A — quy trình CỐ ĐỊNH (docs/design/DOT_DU_LIEU_MOI.md mục 6; Bin chốt 02/12).

Thay vòng ReAct nhiều bước (brain.py) bằng 4 bước tất định + đúng 1 lần gọi LLM:

  1. Từ khóa sinh TẤT ĐỊNH từ cạnh: tên service đích (bao cả `svc.ns`, FQDN) và tên biến env
     trong config trỏ tới đích. LLM không tự chọn từ khóa (lỗi cũ: từ khóa lệch hướng). Không
     dùng cổng làm từ khóa: nhiều đích chung cổng (vd 8080) -> kéo về đoạn mã của đích khác.
  2. Code tự thu bằng chứng: lưu lượng mở rộng (count, số ngày, giao thức); quét source của
     service NGUỒN, bỏ file sinh từ .proto, lấy đoạn ±5 dòng quanh chỗ khớp (giới hạn mỗi file
     và tổng); đếm chỗ nhắc trong README/docs/mô tả PR (chỉ để admin xem).
  3. 1 lần gọi LLM: gán nhãn mỗi đoạn CALL / CONFIG_READ / MENTION / UNRELATED kèm trích dẫn
     nguyên văn. Code KIỂM trích dẫn: không có nguyên văn trong đoạn -> coi như UNRELATED.
  4. Code kết luận (`conclude`):
       có CALL và (có lưu lượng hoặc config sạch)     -> CONFIDENT
       có CALL, không lưu lượng, không config sạch    -> NEEDS_MONITORING
       không lưu lượng, config trỏ service không tồn tại, không CALL -> REJECTED_WITH_EVIDENCE
       còn lại                                         -> INSUFFICIENT_BASIS
     Có lưu lượng thật thì KHÔNG BAO GIỜ loại; tỉ lệ lỗi không phải bằng chứng chống;
     docs/PR/MENTION KHÔNG BAO GIỜ nâng cạnh.

Kết quả có `final_status` / `original_agent_status` nên dùng thẳng được với
`orchestrator_hook.apply_tier2_result`.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional, Protocol

from .llm.labeling import LABELS, LabelingClient
from .models import FinalStatus
from .tools.source_code import GENERATED_FILE_RE

CONTEXT_LINES = 5
MAX_SNIPPETS_PER_FILE = 3
MAX_SNIPPETS = 12
MAX_SNIPPET_CHARS = 1500
CLEAN_CONFIG = ("FOUND_STRUCTURAL", "FOUND_EMBEDDED")
_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "vendor"}
_DOC_NAMES = ("README.md", "README.rst", "README", "docs", ".github")
_TEXT_SUFFIXES = {".py", ".go", ".js", ".ts", ".java", ".cs", ".rb", ".php", ".rs", ".kt", ".scala",
                  ".sh", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".properties",
                  ".env", ".sql", ""}
_SAFE_KEYWORD = re.compile(r"^[A-Za-z0-9_.:\-]{2,128}$")


class TrafficSource(Protocol):
    def fetch_extended_window(self, edge: str, window_days: int) -> dict: ...


@dataclass
class EdgeQuery:
    source_namespace: str
    source_service: str
    destination_namespace: str
    destination_service: str
    protocol: Optional[str] = None
    port: Optional[int] = None
    config_finding: Optional[str] = None          # FOUND_STRUCTURAL | FOUND_EMBEDDED | FOUND_UNRESOLVED | None
    config_unresolved_reason: Optional[str] = None  # vd SERVICE_NOT_FOUND
    config_env_vars: list[str] = field(default_factory=list)

    @property
    def edge_key(self) -> str:
        return f"{self.source_namespace}|{self.source_service}|{self.destination_namespace}|{self.destination_service}"


@dataclass
class Snippet:
    id: str
    path: str
    start_line: int
    end_line: int
    keywords: list[str]
    text: str
    label: str = "UNRELATED"
    quote: str = ""
    reason: str = ""
    quote_verified: bool = False


@dataclass
class FixedResult:
    edge_key: str
    final_status: str
    original_agent_status: str
    rule: str
    traffic: dict
    keywords: list[str]
    snippets: list[Snippet]
    doc_mentions: list[str]
    llm_called: bool
    llm_error: Optional[str] = None
    llm_usage: Optional[dict] = None
    generated_files_skipped: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- bước 1: từ khóa
def build_keywords(edge: EdgeQuery) -> list[str]:
    """Tất định, không phụ thuộc LLM. `svc` khớp cả `svc.ns` và FQDN vì là chuỗi con."""
    kws = [edge.destination_service] + [v for v in edge.config_env_vars if v]
    out, seen = [], set()
    for k in kws:
        if k not in seen and _SAFE_KEYWORD.match(k):
            seen.add(k)
            out.append(k)
    return out


# ---------------------------------------------------------------- bước 2: thu bằng chứng
def _iter_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for name in sorted(filenames):
            yield Path(dirpath) / name


def _is_doc(rel: str) -> bool:
    first = rel.split("/", 1)[0]
    return first in _DOC_NAMES or rel.lower().endswith((".md", ".rst", ".txt"))


def collect_snippets(source_root: str | Path, keywords: list[str]) -> tuple[list[Snippet], list[str], int]:
    """Trả (đoạn code ±5 dòng, các dòng tài liệu/PR có nhắc, số file sinh tự động đã bỏ)."""
    root = Path(source_root).resolve()
    snippets: list[Snippet] = []
    docs: list[str] = []
    generated = 0
    for path in _iter_files(root):
        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() not in _TEXT_SUFFIXES and not _is_doc(rel):
            continue
        if GENERATED_FILE_RE.search(rel):
            generated += 1
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        hits: list[tuple[int, list[str]]] = []
        for i, line in enumerate(lines):
            found = [k for k in keywords if k in line]
            if found:
                hits.append((i, found))
        if not hits:
            continue
        if _is_doc(rel):
            docs += [f"{rel}:{i + 1}: {lines[i].strip()[:200]}" for i, _ in hits]
            continue
        # gộp các chỗ khớp gần nhau thành 1 đoạn
        windows: list[list] = []
        for i, found in hits:
            lo, hi = max(0, i - CONTEXT_LINES), min(len(lines) - 1, i + CONTEXT_LINES)
            if windows and lo <= windows[-1][1] + 1:
                windows[-1][1] = max(windows[-1][1], hi)
                windows[-1][2] |= set(found)
            else:
                windows.append([lo, hi, set(found)])
        for lo, hi, found in windows[:MAX_SNIPPETS_PER_FILE]:
            text = "\n".join(f"{n + 1}: {lines[n]}" for n in range(lo, hi + 1))[:MAX_SNIPPET_CHARS]
            snippets.append(Snippet(id="", path=rel, start_line=lo + 1, end_line=hi + 1,
                                    keywords=sorted(found), text=text))
    snippets = snippets[:MAX_SNIPPETS]
    for i, s in enumerate(snippets, 1):
        s.id = f"s{i}"
    return snippets, docs, generated


# ---------------------------------------------------------------- bước 3: gán nhãn
def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _strip_line_numbers(text: str) -> str:
    return "\n".join(re.sub(r"^\d+: ", "", ln) for ln in text.splitlines())


def build_payload(edge: EdgeQuery, snippets: list[Snippet]) -> str:
    parts = [f"Service NGUỒN: {edge.source_service} (namespace {edge.source_namespace})",
             f"Service ĐÍCH: {edge.destination_service} (namespace {edge.destination_namespace})"
             + (f", cổng {edge.port}" if edge.port else "") + (f", giao thức {edge.protocol}" if edge.protocol else ""),
             "", "Các đoạn mã nguồn của service NGUỒN có nhắc tới đích:"]
    for s in snippets:
        parts.append(f'<snippet id="{s.id}" file="{s.path}" lines="{s.start_line}-{s.end_line}">\n{s.text}\n</snippet>')
    return "\n".join(parts)


def apply_labels(snippets: list[Snippet], raw: dict) -> list[str]:
    """Gắn nhãn vào snippet; trả danh sách cảnh báo. Trích dẫn không có nguyên văn trong
    đoạn -> UNRELATED (không cho LLM bịa bằng chứng)."""
    warnings = []
    by_id = {s.id: s for s in snippets}
    if not isinstance(raw, dict) or not isinstance(raw.get("labels"), list):
        raise ValueError("đầu ra LLM sai schema: thiếu 'labels'")
    for item in raw["labels"]:
        s = by_id.get(item.get("id"))
        if s is None or item.get("label") not in LABELS:
            warnings.append(f"bỏ nhãn không hợp lệ: {item!r}"[:200])
            continue
        quote = str(item.get("quote", ""))
        verified = bool(_norm(quote)) and _norm(quote) in _norm(_strip_line_numbers(s.text))
        s.quote, s.reason, s.quote_verified = quote, str(item.get("reason", ""))[:500], verified
        s.label = item["label"] if verified else "UNRELATED"
        if not verified:
            warnings.append(f"{s.id}: trích dẫn không khớp nguyên văn -> UNRELATED")
    return warnings


# ---------------------------------------------------------------- bước 4: kết luận
def conclude(edge: EdgeQuery, traffic: dict, snippets: list[Snippet]) -> tuple[str, str]:
    has_call = any(s.label == "CALL" for s in snippets)
    has_traffic = (traffic.get("count") or 0) > 0
    clean_config = edge.config_finding in CLEAN_CONFIG
    if has_call and (has_traffic or clean_config):
        return FinalStatus.CONFIDENT.value, "CALL + " + ("lưu lượng" if has_traffic else "config sạch")
    if has_call:
        return FinalStatus.NEEDS_MONITORING.value, "CALL nhưng chưa có lưu lượng/config sạch"
    if (not has_traffic and edge.config_finding == "FOUND_UNRESOLVED"
            and edge.config_unresolved_reason == "SERVICE_NOT_FOUND"):
        return FinalStatus.REJECTED_WITH_EVIDENCE.value, "config trỏ service không tồn tại, không lưu lượng, không CALL"
    return FinalStatus.INSUFFICIENT_BASIS.value, "không có CALL" + (" (có lưu lượng -> không loại)" if has_traffic else "")


def run_fixed(edge: EdgeQuery, *, source_dirs: dict[str, str], traffic: TrafficSource,
              labeler: Optional[LabelingClient], window_days: int = 7) -> FixedResult:
    keywords = build_keywords(edge)
    try:
        stats = dict(traffic.fetch_extended_window(edge.edge_key, window_days))
    except Exception as exc:  # noqa: BLE001 — thiếu lưu lượng không làm hỏng cả phiên
        stats = {"count": 0, "error": str(exc)}
    root = source_dirs.get(edge.source_service)
    snippets, docs, generated = ([], [], 0)
    if root and Path(root).is_dir():
        snippets, docs, generated = collect_snippets(root, keywords)
    llm_called, llm_error, usage = False, None, None
    if snippets and labeler is not None:
        payload = build_payload(edge, snippets)
        ids = [s.id for s in snippets]
        for attempt in range(2):  # sai schema -> gọi lại đúng 1 lần
            try:
                llm_called = True
                raw = labeler.label(payload, ids)
                usage = getattr(labeler, "last_usage", None)
                apply_labels(snippets, raw)
                llm_error = None
                break
            except Exception as exc:  # noqa: BLE001
                llm_error = f"{type(exc).__name__}: {exc}"[:300]
                for s in snippets:
                    s.label, s.quote_verified = "UNRELATED", False
    status, rule = conclude(edge, stats, snippets)
    if root is None:
        rule += " (không có thư mục source của service nguồn)"
    return FixedResult(edge_key=edge.edge_key, final_status=status, original_agent_status=status, rule=rule,
                       traffic=stats, keywords=keywords, snippets=snippets, doc_mentions=docs[:20],
                       llm_called=llm_called, llm_error=llm_error, llm_usage=usage,
                       generated_files_skipped=generated)


def results_to_jsonl(results: list[FixedResult]) -> str:
    return "".join(json.dumps(r.to_dict(), ensure_ascii=False) + "\n" for r in results)
