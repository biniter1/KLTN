"""Đồ thị import, điểm vào và đồ thị gọi có giới hạn (TIER2_AGENT_V2.md mục 3.3).

Dùng để trả lời "điểm gọi này có chạy được không" (E3, mục 5) theo 3 mức:
- PASS: tìm được chuỗi gọi từ 1 điểm vào tới hàm chứa điểm gọi;
- FAIL: chắc chắn không chạy (module không được import từ điểm vào; hàm không được
  nhắc tới ở bất cứ đâu) VÀ service không dùng import/tra cứu động;
- UNKNOWN: còn lại. Không bao giờ quy UNKNOWN về FAIL.

Nguyên tắc: thà nhận nhầm là chạy được (cạnh thừa -> admin xem) còn hơn nhận nhầm là
code chết (cạnh thật bị đề xuất loại).
"""

from __future__ import annotations

import ast
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Optional

from .models import FAIL, PASS, UNKNOWN, Reachability, TraceStep
from .resolve import canonical, self_attr_bindings
from .source_index import FuncInfo, ModuleInfo, ServiceIndex, _is_main_guard, module_name_of

# Decorator chỉ bọc hàm, KHÔNG đăng ký hàm vào framework -> không làm hàm thành điểm vào
WRAPPER_DECORATORS = {
    "staticmethod", "classmethod", "property", "abstractmethod", "abc.abstractmethod",
    "functools.wraps", "functools.lru_cache", "functools.cache", "functools.cached_property",
    "lru_cache", "cache", "cached_property", "wraps", "contextmanager", "contextlib.contextmanager",
    "asynccontextmanager", "contextlib.asynccontextmanager", "dataclass", "dataclasses.dataclass",
    "retry", "tenacity.retry", "backoff.on_exception", "backoff.on_predicate", "typing.overload", "overload",
}
DYNAMIC_CALLS = {"importlib.import_module", "__import__", "globals", "locals", "vars", "getattr"}

Node = tuple[str, str]   # (module, qualname | "<module>" | "<main>")


@dataclass
class Edge:
    parent: Node
    line: int
    how: str              # "call" / "ref" / "import" / "init"


@dataclass
class CallGraph:
    index: ServiceIndex
    entry_modules: list[str]
    entry_reason: dict[str, str]
    reachable_modules: set[str]
    imported_by: dict[str, tuple[str, int]]            # module -> (module import nó, dòng)
    parent: dict[Node, Optional[Edge]] = field(default_factory=dict)
    dynamic: list[str] = field(default_factory=list)   # dấu hiệu tra cứu/import động
    mentioned: set[str] = field(default_factory=set)   # mọi tên/thuộc tính/chuỗi xuất hiện trong code chạy được

    # ------------------------------------------------------------ hỏi đáp
    def reachability(self, module: str, qualname: str) -> Reachability:
        m = self.index.modules.get(module)
        if m is not None and m.is_test and module not in self.entry_modules:
            return Reachability(FAIL, "chỉ nằm trong file test")
        if not self.entry_modules:
            return Reachability(UNKNOWN, "không xác định được điểm vào của service")
        node: Node = (module, qualname if qualname != "<module>" else "<module>")
        if node not in self.parent and qualname not in ("<module>",):
            # hàm lồng / phương thức không đánh chỉ mục: dùng hàm cha gần nhất có trong chỉ mục
            parts = qualname.split(".")
            for i in range(len(parts) - 1, 0, -1):
                cand = (module, ".".join(parts[:i]))
                if cand in self.parent:
                    node = cand
                    break
        if node in self.parent:
            return Reachability(PASS, self._entry_label(node), self.chain(node))
        if module not in self.reachable_modules:
            if self.dynamic or module.split(".")[-1] in self.mentioned_strings:
                return Reachability(UNKNOWN, f"module `{module}` không được import tĩnh, nhưng service có "
                                             f"dấu hiệu import động ({', '.join(self.dynamic[:2]) or 'chuỗi tên module'})")
            return Reachability(FAIL, f"module `{module}` không được import từ điểm vào "
                                      f"({', '.join(self.entry_modules)})")
        name = qualname.split(".")[-1]
        if name not in self.mentioned and not self.dynamic:
            return Reachability(FAIL, f"hàm `{qualname}` không được gọi hay tham chiếu ở đâu")
        return Reachability(UNKNOWN, f"không lần được đường gọi tĩnh tới `{qualname}`")

    @property
    def mentioned_strings(self) -> set[str]:
        return self.mentioned

    def _entry_label(self, node: Node) -> str:
        cur = node
        while self.parent.get(cur) is not None:
            cur = self.parent[cur].parent
        mod, q = cur
        if q == "<main>":
            return f"chạy từ `if __name__ == \"__main__\"` của `{mod}`"
        if q == "<module>":
            return f"chạy khi nạp module `{mod}` ({self.entry_reason.get(mod, 'được import')})"
        f = self.index.modules[mod].functions.get(q)
        deco = f.decorators[0] if f and f.decorators else "?"
        return f"hàm `{q}` được đăng ký bằng decorator `@{deco}`"

    def chain(self, node: Node) -> list[TraceStep]:
        """Chuỗi từ điểm vào tới `node`: mỗi bước là chỗ gọi/tham chiếu (file, dòng)."""
        steps: list[TraceStep] = []
        cur = node
        seen = set()
        while cur in self.parent and cur not in seen:
            seen.add(cur)
            e = self.parent[cur]
            if e is None:
                mod, q = cur
                m = self.index.modules[mod]
                if q in m.functions:
                    fn = m.functions[q].node
                    ln = fn.decorator_list[0].lineno if fn.decorator_list else fn.lineno
                    steps.append(TraceStep(file=m.path, line=ln, quote=m.line(ln), symbol=q, note="điểm vào"))
                elif q == "<main>":
                    ln = m.main_block[0].lineno if m.main_block else 1
                    steps.append(TraceStep(file=m.path, line=ln, quote=m.line(ln), symbol="<main>", note="điểm vào"))
                else:
                    steps.append(TraceStep(file=m.path, line=1, symbol="<module>",
                                           note=f"điểm vào: {self.entry_reason.get(mod, 'module')}"))
                break
            pm = self.index.modules[e.parent[0]]
            steps.append(TraceStep(file=pm.path, line=e.line, quote=pm.line(e.line), symbol=e.parent[1],
                                   note=None if e.how == "call" else e.how))
            cur = e.parent
        return list(reversed(steps))


# ---------------------------------------------------------------- điểm vào
def entry_files_from_commands(commands: Iterable[list[str]]) -> list[str]:
    """Rút file/module điểm vào từ command+args của container."""
    out = []
    for cmd in commands:
        toks = [t for part in cmd for t in str(part).split()]
        for i, t in enumerate(toks):
            if t.endswith(".py"):
                out.append(t)
            elif t == "-m" and i + 1 < len(toks):
                out.append(toks[i + 1].replace(".", "/") + ".py")
            elif ":" in t and not t.startswith("-") and "/" not in t and "=" not in t:
                mod = t.split(":", 1)[0]
                if mod.replace(".", "").replace("_", "").isalnum():
                    out.append(mod.replace(".", "/") + ".py")
    return out


def _match_entry(index: ServiceIndex, path: str) -> Optional[str]:
    path = path.replace("\\", "/")
    for rel, m in index.by_path.items():
        if path == rel or path.endswith("/" + rel):
            return m.name
    return None


# ---------------------------------------------------------------- dựng đồ thị
def _module_imports(index: ServiceIndex, m: ModuleInfo) -> list[tuple[str, int]]:
    out = []
    for node in ast.walk(m.tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                parts = a.name.split(".")
                for i in range(1, len(parts) + 1):
                    name = ".".join(parts[:i])
                    if name in index.modules:
                        out.append((name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                full = m.imports.get(a.asname or a.name)
                if full is None:
                    continue
                hit = index.local(full)
                if hit:
                    out.append((hit[0].name, node.lineno))
                    # import gói -> gói __init__ cũng chạy
                parts = full.split(".")
                for i in range(1, len(parts)):
                    pkg = ".".join(parts[:i])
                    if pkg in index.modules:
                        out.append((pkg, node.lineno))
        elif isinstance(node, ast.Call):
            name = canonical(node.func, m)
            if name in ("importlib.import_module", "__import__") and node.args \
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value in index.modules:
                out.append((node.args[0].value, node.lineno))
    return out


def _dynamic_markers(m: ModuleInfo) -> list[str]:
    out = []
    for node in ast.walk(m.tree):
        if isinstance(node, ast.Call):
            name = canonical(node.func, m)
            if name in ("importlib.import_module", "__import__"):
                if not (node.args and isinstance(node.args[0], ast.Constant)):
                    out.append(f"{m.path}:{node.lineno} {name}")
            elif name == "getattr" and len(node.args) >= 2 and not isinstance(node.args[1], ast.Constant):
                out.append(f"{m.path}:{node.lineno} getattr động")
            elif name in ("globals", "locals", "vars"):
                out.append(f"{m.path}:{node.lineno} {name}()")
    return out


def _is_registration(fi: FuncInfo, m: ModuleInfo) -> bool:
    for d in fi.node.decorator_list:
        target = d.func if isinstance(d, ast.Call) else d
        name = canonical(target, m) or ast.unparse(target)
        short = name.split(".")[-1]
        if name in WRAPPER_DECORATORS or short in WRAPPER_DECORATORS:
            continue
        if name.startswith("pytest."):
            continue
        return True
    return False


class _Resolver:
    """Tìm các hàm mà 1 thân hàm gọi hoặc tham chiếu."""

    def __init__(self, index: ServiceIndex) -> None:
        self.index = index

    def _func(self, module: ModuleInfo, full: str) -> Optional[Node]:
        if full in module.functions:
            return (module.name, full)
        if full in module.classes:
            return self._ctor(module, full)
        hit = self.index.local(full)
        if hit:
            mod, rest = hit
            if rest == "":
                return (mod.name, "<module>")
            if rest in mod.functions:
                return (mod.name, rest)
            if rest in mod.classes:
                return self._ctor(mod, rest)
        return None

    def _ctor(self, module: ModuleInfo, cls: str) -> Node:
        for q in (f"{cls}.__init__", f"{cls}.__post_init__"):
            if q in module.functions:
                return (module.name, q)
        return (module.name, f"<class {cls}>")

    def _class_of_value(self, module: ModuleInfo, value: ast.expr) -> Optional[tuple[ModuleInfo, str]]:
        if not isinstance(value, ast.Call):
            return None
        name = canonical(value.func, module)
        if name is None:
            return None
        if name in module.classes:
            return module, name
        hit = self.index.local(name)
        if hit and hit[1] in hit[0].classes:
            return hit[0], hit[1]
        return None

    def _instance_class(self, module: ModuleInfo, cls: Optional[str], func: Optional[ast.AST],
                        obj: ast.expr) -> Optional[tuple[ModuleInfo, str]]:
        if isinstance(obj, ast.Name):
            if func is not None:
                for node in ast.walk(func):
                    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == obj.id
                                                             for t in node.targets):
                        r = self._class_of_value(module, node.value)
                        if r:
                            return r
            if obj.id in module.assigns:
                return self._class_of_value(module, module.assigns[obj.id][-1])
            full = module.imports.get(obj.id)
            if full:
                hit = self.index.local(full)
                if hit and hit[1] in hit[0].assigns:
                    return self._class_of_value(hit[0], hit[0].assigns[hit[1]][-1])
        if (isinstance(obj, ast.Attribute) and isinstance(obj.value, ast.Name) and obj.value.id == "self"
                and cls is not None):
            for _, _, value in self_attr_bindings(module, cls, obj.attr):
                r = self._class_of_value(module, value)
                if r:
                    return r
        return None

    def targets(self, module: ModuleInfo, cls: Optional[str], body_owner: Optional[ast.AST],
                nodes: Iterable[ast.AST]) -> list[tuple[Node, int, str]]:
        out = []
        for node in nodes:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    t = self._call_target(module, cls, body_owner, sub.func)
                    if t:
                        out.append((t, sub.lineno, "call"))
                elif isinstance(sub, (ast.Name, ast.Attribute)) and isinstance(getattr(sub, "ctx", None), ast.Load):
                    # tham chiếu không gọi: callback, đăng ký handler, Thread(target=f)
                    t = self._call_target(module, cls, body_owner, sub)
                    if t and t[1] != "<module>" and not t[1].startswith("<class"):
                        out.append((t, sub.lineno, "ref"))
        return out

    def _call_target(self, module: ModuleInfo, cls: Optional[str], owner: Optional[ast.AST],
                     func: ast.expr) -> Optional[Node]:
        if isinstance(func, ast.Name):
            if func.id in module.functions or func.id in module.classes:
                return self._func(module, func.id)
            full = module.imports.get(func.id)
            return self._func(module, full) if full else None
        if isinstance(func, ast.Attribute):
            if isinstance(func.value, ast.Name) and func.value.id in ("self", "cls") and cls is not None:
                q = f"{cls}.{func.attr}"
                return (module.name, q) if q in module.functions else None
            full = canonical(func, module)
            if full:
                t = self._func(module, full)
                if t:
                    return t
                if full in module.functions:
                    return (module.name, full)
            inst = self._instance_class(module, cls, owner, func.value)
            if inst:
                mod, c = inst
                q = f"{c}.{func.attr}"
                return (mod.name, q) if q in mod.functions else None
        return None


def build_call_graph(index: ServiceIndex, entry_paths: Iterable[str] = ()) -> CallGraph:
    entry_modules: list[str] = []
    reason: dict[str, str] = {}
    for p in entry_paths:
        name = _match_entry(index, p)
        if name and name not in entry_modules:
            entry_modules.append(name)
            reason[name] = f"lệnh container chạy `{p}`"
    for m in index.iter_modules(include_tests=False):
        if m.main_block and m.name not in entry_modules:
            entry_modules.append(m.name)
            reason[m.name] = "có khối `if __name__ == \"__main__\"`"

    # import closure
    reachable: set[str] = set()
    imported_by: dict[str, tuple[str, int]] = {}
    q = deque(entry_modules)
    reachable.update(entry_modules)
    while q:
        cur = q.popleft()
        for dep, line in _module_imports(index, index.modules[cur]):
            if dep not in reachable:
                reachable.add(dep)
                imported_by[dep] = (cur, line)
                q.append(dep)

    g = CallGraph(index, entry_modules, reason, reachable, imported_by)
    for name in reachable:
        m = index.modules[name]
        g.dynamic.extend(_dynamic_markers(m))
        for node in ast.walk(m.tree):
            if isinstance(node, ast.Name):
                g.mentioned.add(node.id)
            elif isinstance(node, ast.Attribute):
                g.mentioned.add(node.attr)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) < 200:
                g.mentioned.add(node.value)
        # tên hàm tự xuất hiện ở chính lệnh def không tính là "được nhắc tới" (def không phải Name)

    # BFS đồ thị gọi
    res = _Resolver(index)
    parent: dict[Node, Optional[Edge]] = {}
    work: deque[Node] = deque()

    def push(node: Node, edge: Optional[Edge]) -> None:
        if node not in parent:
            parent[node] = edge
            work.append(node)

    for name in entry_modules:
        push((name, "<main>"), None)
        push((name, "<module>"), None)
    for name in sorted(reachable):
        m = index.modules[name]
        if name not in entry_modules:
            src, line = imported_by[name]
            push((name, "<module>"), Edge((src, "<module>"), line, "import"))
        for qn, fi in m.functions.items():
            if _is_registration(fi, m):
                push((name, qn), None)

    while work:
        node = work.popleft()
        mod_name, qn = node
        m = index.modules.get(mod_name)
        if m is None or qn.startswith("<class"):
            continue
        if qn == "<main>":
            body, cls, owner = m.main_block, None, None
        elif qn == "<module>":
            body = [s for s in m.tree.body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    and not (isinstance(s, ast.If) and _is_main_guard(s.test))]
            # lệnh ở thân lớp (thuộc tính lớp) cũng chạy khi nạp module
            for s in m.tree.body:
                if isinstance(s, ast.ClassDef):
                    body += [b for b in s.body if not isinstance(b, (ast.FunctionDef, ast.AsyncFunctionDef))]
                    body += s.decorator_list
                elif isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    body += s.decorator_list + s.args.defaults
            cls, owner = None, None
        else:
            fi = m.functions.get(qn)
            if fi is None:
                continue
            body, cls, owner = fi.node.body, fi.cls, fi.node
        for target, line, how in res.targets(m, cls, owner, body):
            push(target, Edge(node, line, how))
    g.parent = parent
    return g


__all__ = ["CallGraph", "build_call_graph", "entry_files_from_commands", "module_name_of"]
