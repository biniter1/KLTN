"""Tool chỉ đọc cho agent v2 (TIER2_AGENT_V2.md mục 4.2).

Mọi tool giới hạn trong thư mục source của ĐÚNG service đang hỏi: đường dẫn tuyệt đối,
`..`, symlink trỏ ra ngoài đều bị từ chối. Đầu ra đi qua `security.sanitize` (chặn hẳn nếu
lộ credential) và `security.check_injection` (redact chỉ thị chèn), rồi cắt độ dài.
Giá trị env lấy từ Secret không bao giờ được trả ra.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Optional, Protocol

from ..security import check_injection, sanitize
from ..static.resolve import self_attr_bindings
from ..static.scan import ServiceScan
from ..static.source_index import SKIP_DIRS

TEXT_SUFFIXES = {".py", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".md", ".txt", ".rst",
                 ".sh", ".env", ".properties", ".proto"}
TEXT_NAMES = {"Dockerfile", "Procfile", "Makefile", "requirements.txt"}
MAX_FILE_BYTES = 256 * 1024
MAX_HITS = 40
MAX_READ_LINES = 120
OUTPUT_CAP = 3000
PATTERN_MAX = 128


class ToolInputError(ValueError):
    pass


class TrafficLookup(Protocol):
    def lookup(self, source: str, destination: str, days: int) -> Optional[dict]:
        """dict {count, distinct_days, available_days} hoặc None nếu không có dữ liệu cho cặp này."""
        ...


@dataclass
class ToolCall:
    name: str
    input: dict
    output: str
    error: bool = False
    blocked: bool = False
    redacted: bool = False


def _clean(text: str) -> tuple[str, bool, bool]:
    out, blocked = sanitize(text)
    if blocked:
        return out, True, False
    chk = check_injection(out)
    out = chk.text
    if len(out) > OUTPUT_CAP:
        out = out[:OUTPUT_CAP] + f"\n... (cắt bớt, còn {len(chk.text) - OUTPUT_CAP} ký tự)"
    return out, False, chk.flagged


class NavTools:
    """Bộ tool cho 1 service. `traffic` có thể None (khi đó tool traffic báo không có dữ liệu)."""

    NAMES = ("list_files", "search_code", "read_file", "find_definition", "find_references",
             "resolve_config", "traffic_window")

    def __init__(self, scan: ServiceScan, traffic: Optional[TrafficLookup] = None,
                 tier1_window_days: int = 7) -> None:
        self.scan = scan
        self.root = Path(scan.root).resolve()
        self.traffic = traffic
        self.tier1_window_days = tier1_window_days
        self._files: Optional[list[str]] = None

    # ------------------------------------------------------------ tiện ích
    def _all_files(self) -> list[str]:
        if self._files is None:
            out = []
            for p in sorted(self.root.rglob("*")):
                rel = p.relative_to(self.root)
                if any(part in SKIP_DIRS for part in rel.parts) or not p.is_file():
                    continue
                if p.is_symlink() and not str(p.resolve()).startswith(str(self.root)):
                    continue
                out.append(rel.as_posix())
            self._files = out
        return self._files

    def _is_text(self, rel: str) -> bool:
        p = PurePosixPath(rel)
        return p.suffix in TEXT_SUFFIXES or p.name in TEXT_NAMES

    def _safe(self, rel: str) -> Path:
        if not isinstance(rel, str) or not rel:
            raise ToolInputError("thiếu path")
        p = PurePosixPath(rel.replace("\\", "/"))
        if p.is_absolute() or ".." in p.parts:
            raise ToolInputError("path phải là đường dẫn tương đối trong source của service")
        full = (self.root / str(p)).resolve()
        if not str(full).startswith(str(self.root)):
            raise ToolInputError("path nằm ngoài source của service")
        return full

    def _read_lines(self, rel: str) -> list[str]:
        full = self._safe(rel)
        if not full.is_file():
            raise ToolInputError(f"không có file `{rel}`")
        if not self._is_text(rel):
            raise ToolInputError(f"`{rel}` không phải file văn bản được phép đọc")
        if full.stat().st_size > MAX_FILE_BYTES:
            raise ToolInputError(f"`{rel}` quá lớn")
        return full.read_text(encoding="utf-8", errors="replace").splitlines()

    # ------------------------------------------------------------ tool
    def list_files(self, inp: dict) -> str:
        d = (inp.get("dir") or "").strip().strip("/")
        if d:
            self._safe(d)
        files = [f for f in self._all_files() if not d or f.startswith(d + "/")]
        if not files:
            return f"không có file nào trong `{d or '.'}`"
        head = files[:200]
        more = f"\n... và {len(files) - 200} file nữa" if len(files) > 200 else ""
        return "\n".join(head) + more

    def search_code(self, inp: dict) -> str:
        pattern = inp.get("pattern")
        if not isinstance(pattern, str) or not pattern or len(pattern) > PATTERN_MAX:
            raise ToolInputError(f"pattern phải là chuỗi 1–{PATTERN_MAX} ký tự")
        if inp.get("regex"):
            try:
                rx = re.compile(pattern)
            except re.error as exc:
                raise ToolInputError(f"regex lỗi: {exc}") from exc
            match = rx.search
        else:
            match = lambda line: pattern in line  # noqa: E731
        hits = []
        for rel in self._all_files():
            if not self._is_text(rel):
                continue
            try:
                lines = self._read_lines(rel)
            except ToolInputError:
                continue
            for i, line in enumerate(lines, 1):
                if match(line):
                    hits.append(f"{rel}:{i}: {line.strip()[:200]}")
                    if len(hits) >= MAX_HITS:
                        return "\n".join(hits) + f"\n... (dừng ở {MAX_HITS} kết quả, hãy thu hẹp pattern)"
        return "\n".join(hits) if hits else f"không tìm thấy `{pattern}`"

    def read_file(self, inp: dict) -> str:
        rel = inp.get("path")
        lines = self._read_lines(rel)
        try:
            start = max(1, int(inp.get("start", 1)))
            end = int(inp.get("end", start + 79))
        except (TypeError, ValueError) as exc:
            raise ToolInputError("start/end phải là số") from exc
        end = min(len(lines), end, start + MAX_READ_LINES - 1)
        if start > len(lines):
            return f"`{rel}` chỉ có {len(lines)} dòng"
        body = "\n".join(f"{i:5d}| {lines[i - 1]}" for i in range(start, end + 1))
        tail = f"\n(hết file, {len(lines)} dòng)" if end == len(lines) else f"\n(còn tới dòng {len(lines)})"
        return f"{rel} dòng {start}-{end}:\n{body}{tail}"

    def find_definition(self, inp: dict) -> str:
        name = self._name(inp)
        out = []
        idx = self.scan.index
        for m in idx.iter_modules():
            for q, f in m.functions.items():
                if q == name or q.endswith("." + name):
                    out.append(f"{m.path}:{f.node.lineno} def {q} | {m.line(f.node.lineno)}")
            for c, node in m.classes.items():
                if c == name:
                    out.append(f"{m.path}:{node.lineno} class {c} | {m.line(node.lineno)}")
                for _, ln, _ in self_attr_bindings(m, c, name):
                    out.append(f"{m.path}:{ln} gán self.{name} trong {c} | {m.line(ln)}")
            for ln in m.assign_lines.get(name, []):
                out.append(f"{m.path}:{ln} gán cấp module | {m.line(ln)}")
            if name in m.imports:
                out.append(f"{m.path}: import `{name}` = `{m.imports[name]}`")
        return "\n".join(out[:MAX_HITS]) if out else f"không tìm thấy định nghĩa `{name}`"

    def find_references(self, inp: dict) -> str:
        name = self._name(inp)
        out = []
        for m in self.scan.index.iter_modules():
            seen = set()
            for node in ast.walk(m.tree):
                hit = ((isinstance(node, ast.Name) and node.id == name)
                       or (isinstance(node, ast.Attribute) and node.attr == name)
                       or (isinstance(node, ast.Constant) and node.value == name)
                       or (isinstance(node, (ast.Import, ast.ImportFrom))
                           and any((a.asname or a.name).split(".")[-1] == name or a.name == name
                                   for a in node.names)))
                if hit and node.lineno not in seen:
                    seen.add(node.lineno)
                    out.append(f"{m.path}:{node.lineno}: {m.line(node.lineno)[:200]}")
        out.sort()
        if len(out) > MAX_HITS:
            return "\n".join(out[:MAX_HITS]) + f"\n... ({len(out) - MAX_HITS} chỗ nữa)"
        return "\n".join(out) if out else f"không có chỗ nào dùng `{name}`"

    def resolve_config(self, inp: dict) -> str:
        key = inp.get("key")
        env = self.scan.env
        if key in (None, "", "*"):
            if not env:
                return "workload không có biến env nào trong manifest"
            return "các biến env của workload: " + ", ".join(sorted(env))
        if not isinstance(key, str) or len(key) > PATTERN_MAX:
            raise ToolInputError("key không hợp lệ")
        ev = env.get(key)
        if ev is None:
            return f"env `{key}` KHÔNG có trong manifest của workload"
        if ev.from_secret:
            return f"env `{key}` lấy từ Secret ({ev.origin[7:]}); giá trị không được đọc"
        if ev.value is None:
            return f"env `{key}` không có giá trị tĩnh (nguồn: {ev.origin})"
        return f"env `{key}` = {ev.value!r} (nguồn: {ev.origin})"

    def traffic_window(self, inp: dict) -> str:
        dst = inp.get("destination")
        if not isinstance(dst, str) or not dst:
            raise ToolInputError("thiếu destination")
        try:
            days = int(inp.get("days", self.tier1_window_days))
        except (TypeError, ValueError) as exc:
            raise ToolInputError("days phải là số") from exc
        if self.traffic is None:
            return "NO_LONGER_HISTORY: không có nguồn dữ liệu traffic cho phiên này"
        stats = self.traffic.lookup(self.scan.service, dst, days)
        if stats is None:
            return f"NO_DATA: không có series traffic nào cho {self.scan.service} -> {dst}"
        avail = stats.get("available_days", days)
        base = (f"{self.scan.service} -> {dst}: count={stats.get('count', 0)}, "
                f"distinct_days={stats.get('distinct_days', 0)} trong {min(avail, days)} ngày có dữ liệu")
        if avail < days:
            return f"NO_LONGER_HISTORY: chỉ có {avail} ngày dữ liệu (hỏi {days}). {base}"
        return base

    # ------------------------------------------------------------ phân phối
    def _name(self, inp: dict) -> str:
        name = inp.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,100}", name):
            raise ToolInputError("name phải là 1 định danh Python")
        return name

    def call(self, name: str, inp: dict) -> ToolCall:
        fn: Optional[Callable[[dict], str]] = getattr(self, name, None) if name in self.NAMES else None
        if fn is None:
            return ToolCall(name, inp, f"tool lạ `{name}`", error=True)
        if not isinstance(inp, dict):
            return ToolCall(name, {}, "tool_input phải là object", error=True)
        try:
            raw = fn(inp)
        except ToolInputError as exc:
            return ToolCall(name, inp, f"lỗi đầu vào: {exc}", error=True)
        out, blocked, redacted = _clean(raw)
        return ToolCall(name, inp, out, blocked=blocked, redacted=redacted)


TOOL_DOCS = {
    "list_files": '{"dir": "<thư mục tương đối, rỗng = gốc>"} — liệt kê file',
    "search_code": '{"pattern": "<chuỗi>", "regex": false} — tìm trong mọi file văn bản, trả file:dòng',
    "read_file": '{"path": "<file>", "start": 1, "end": 80} — đọc đoạn file có số dòng (tối đa 120 dòng)',
    "find_definition": '{"name": "<tên>"} — nơi định nghĩa hàm/lớp/biến, phép gán self.<tên>, import',
    "find_references": '{"name": "<tên>"} — mọi chỗ dùng tên (Name, thuộc tính, chuỗi)',
    "resolve_config": '{"key": "<TÊN_ENV>" hoặc "*"} — giá trị env trong manifest của workload',
    "traffic_window": '{"destination": "<service>", "days": 30} — traffic đã quan sát; '
                      'NO_LONGER_HISTORY nghĩa là không có dữ liệu dài như vậy, KHÔNG phải 0',
}
