"""Chỉ mục source Python của 1 service: module, import, hàm, lớp, phép gán.

Dùng chung cho tìm điểm gọi (call_sites), phân giải địa chỉ (resolve), đồ thị gọi
(call_graph), và cho tool điều hướng code của agent (find_definition / find_references).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "site-packages", "node_modules", ".tox", "build", "dist"}


def is_generated_stub(rel: str) -> bool:
    """File stub sinh tự động (protobuf/gRPC): không chứa điểm gọi (mục 3.1)."""
    name = Path(rel).name
    return name.endswith("_pb2.py") or name.endswith("_pb2_grpc.py") or name.endswith("_pb2.pyi")


def is_test_file(rel: str) -> bool:
    p = Path(rel)
    return (p.name.startswith("test_") or p.name.endswith("_test.py") or p.name == "conftest.py"
            or any(part in ("tests", "test") for part in p.parts[:-1]))


def module_name_of(rel: str) -> str:
    p = Path(rel).with_suffix("")
    parts = list(p.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else "__init__"


def dotted(node: ast.AST) -> Optional[str]:
    """`a.b.c` -> "a.b.c"; trả None nếu không phải chuỗi Name/Attribute thuần."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _is_main_guard(test: ast.expr) -> bool:
    return (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name) and test.left.id == "__name__"
            and len(test.comparators) == 1 and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value == "__main__")


@dataclass
class FuncInfo:
    module: str
    qualname: str                 # "f", "Cls.m", "f.<locals>.g" không hỗ trợ -> hàm lồng bỏ qua
    node: ast.AST                 # FunctionDef / AsyncFunctionDef
    cls: Optional[str]
    decorators: list[str]

    @property
    def name(self) -> str:
        return self.qualname.rsplit(".", 1)[-1]


@dataclass
class ModuleInfo:
    name: str
    path: str
    lines: list[str]
    tree: Optional[ast.Module]
    is_test: bool
    parse_error: Optional[str] = None
    imports: dict[str, str] = field(default_factory=dict)        # alias cục bộ -> tên đầy đủ
    functions: dict[str, FuncInfo] = field(default_factory=dict)
    classes: dict[str, ast.ClassDef] = field(default_factory=dict)
    assigns: dict[str, list[ast.expr]] = field(default_factory=dict)  # gán cấp module, theo tên
    assign_lines: dict[str, list[int]] = field(default_factory=dict)
    main_block: list[ast.stmt] = field(default_factory=list)

    def line(self, n: int) -> str:
        return self.lines[n - 1].strip() if 1 <= n <= len(self.lines) else ""


@dataclass
class ServiceIndex:
    service: str
    root: Path
    modules: dict[str, ModuleInfo] = field(default_factory=dict)   # tên module -> info
    by_path: dict[str, ModuleInfo] = field(default_factory=dict)
    skipped_stubs: list[str] = field(default_factory=list)

    def local(self, full: str) -> Optional[tuple[ModuleInfo, str]]:
        """Tách tên đầy đủ thành (module cục bộ, phần còn lại). Khớp tiền tố dài nhất."""
        parts = full.split(".")
        for i in range(len(parts), 0, -1):
            mod = ".".join(parts[:i])
            if mod in self.modules:
                return self.modules[mod], ".".join(parts[i:])
        return None

    def iter_modules(self, include_tests: bool = True) -> Iterator[ModuleInfo]:
        for m in self.modules.values():
            if include_tests or not m.is_test:
                yield m


# ---------------------------------------------------------------- dựng chỉ mục
def _resolve_relative(module: str, is_pkg: bool, level: int, target: Optional[str]) -> str:
    base = module.split(".") if module != "__init__" else []
    if not is_pkg:
        base = base[:-1]
    if level > 1:
        base = base[: len(base) - (level - 1)]
    return ".".join(base + ([target] if target else []))


def _index_module(m: ModuleInfo) -> None:
    tree = m.tree
    is_pkg = m.path.endswith("__init__.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    m.imports[a.asname] = a.name
                else:
                    top = a.name.split(".")[0]
                    m.imports.setdefault(top, top)
                    m.imports[a.name] = a.name   # để `a.b.f` tra được trực tiếp
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = _resolve_relative(m.name, is_pkg, node.level, node.module)
            for a in node.names:
                if a.name == "*":
                    continue
                m.imports[a.asname or a.name] = f"{base}.{a.name}" if base else a.name

    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            m.functions[stmt.name] = FuncInfo(m.name, stmt.name, stmt, None,
                                              [ast.unparse(d) for d in stmt.decorator_list])
        elif isinstance(stmt, ast.ClassDef):
            m.classes[stmt.name] = stmt
            for sub in stmt.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    q = f"{stmt.name}.{sub.name}"
                    m.functions[q] = FuncInfo(m.name, q, sub, stmt.name,
                                              [ast.unparse(d) for d in sub.decorator_list])
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            if stmt.value is None:
                continue
            for t in targets:
                if isinstance(t, ast.Name):
                    m.assigns.setdefault(t.id, []).append(stmt.value)
                    m.assign_lines.setdefault(t.id, []).append(stmt.lineno)
        elif isinstance(stmt, ast.If) and _is_main_guard(stmt.test):
            m.main_block.extend(stmt.body)


def build_index(service: str, root: str | Path) -> ServiceIndex:
    root = Path(root)
    idx = ServiceIndex(service=service, root=root)
    for f in sorted(root.rglob("*.py")):
        rel = f.relative_to(root).as_posix()
        if any(part in SKIP_DIRS for part in Path(rel).parts):
            continue
        if is_generated_stub(rel):
            idx.skipped_stubs.append(rel)
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        m = ModuleInfo(name=module_name_of(rel), path=rel, lines=text.splitlines(), tree=None,
                       is_test=is_test_file(rel))
        try:
            m.tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            m.parse_error = f"{exc.msg} (dòng {exc.lineno})"
            m.tree = ast.Module(body=[], type_ignores=[])
        _index_module(m)
        idx.modules[m.name] = m
        idx.by_path[rel] = m
    return idx


# ---------------------------------------------------------------- duyệt có phạm vi
class ScopedVisitor(ast.NodeVisitor):
    """NodeVisitor biết hàm/lớp bao ngoài (qualname dạng "Cls.m")."""

    def __init__(self) -> None:
        self.scope: list[str] = []
        self.class_stack: list[str] = []
        self.func_stack: list[ast.AST] = []

    @property
    def qualname(self) -> str:
        return ".".join(self.scope) if self.scope else "<module>"

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope.append(node.name)
        self.class_stack.append(node.name)
        self.generic_visit(node)
        self.class_stack.pop()
        self.scope.pop()

    def _visit_func(self, node) -> None:
        self.scope.append(node.name)
        self.func_stack.append(node)
        self.generic_visit(node)
        self.func_stack.pop()
        self.scope.pop()

    visit_FunctionDef = _visit_func
    visit_AsyncFunctionDef = _visit_func
