"""Phân giải biểu thức địa chỉ của điểm gọi (TIER2_AGENT_V2.md mục 3.2).

Phạm vi cố ý giới hạn, để phần còn lại thành câu hỏi cho agent:
- hằng, f-string, nối chuỗi, `%` và `.format` với các phần đã biết;
- biến cục bộ (lần gán cuối trước dòng dùng), hằng cấp module, `from local import X`;
- `self.x` gán đúng 1 nơi trong lớp; thuộc tính lớp; dict literal tra khoá hằng;
- `os.environ[...]`, `os.environ.get`, `os.getenv` tra env của workload trong manifest;
- hàm cục bộ không tham số chỉ có 1 `return`.
KHÔNG lần theo tham số hàm qua nơi gọi (đó là việc của agent), không chạy code.
"""

from __future__ import annotations

import ast
import ipaddress
import re
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit

from .k8s_targets import ClusterInfo, EnvValue
from .models import (
    KIND_GRPC,
    KIND_HTTP,
    KIND_POSTGRES,
    KIND_REDIS,
    KIND_SOCKET,
    PROTOCOL_OF_KIND,
    Target,
    TraceStep,
)
from .source_index import FuncInfo, ModuleInfo, ServiceIndex, dotted

MAX_DEPTH = 12

ENV_GET = {"os.environ.get", "os.getenv", "os.environ.setdefault"}
OPAQUE_CALLS = {"input", "eval", "exec", "__import__", "importlib.import_module", "builtins.input"}
OPAQUE_NAMES = {"sys.argv", "flask.request", "fastapi.Request", "sys.stdin"}

# Lớp client có trạng thái: lời gọi phương thức trên instance là điểm gọi
CLIENT_CLASSES = {
    "requests.Session", "requests.sessions.Session",
    "httpx.Client", "httpx.AsyncClient",
    "socket.socket",
}


# ---------------------------------------------------------------- giá trị
@dataclass
class Value:
    kind: str                         # const / dict / tuple / ctor / unresolved / opaque
    value: object = None
    trace: list[TraceStep] = field(default_factory=list)
    reason: str = ""
    ctx: Optional["Ctx"] = None       # cho dict/tuple: ngữ cảnh để đánh giá phần tử

    @property
    def ok(self) -> bool:
        return self.kind == "const"

    def with_step(self, step: Optional[TraceStep]) -> "Value":
        if step is not None:
            self.trace.insert(0, step)
        return self


def _unres(reason: str) -> Value:
    return Value("unresolved", reason=reason)


def _opaque(reason: str) -> Value:
    return Value("opaque", reason=reason)


@dataclass
class Ctx:
    index: ServiceIndex
    module: ModuleInfo
    env: dict[str, EnvValue]
    cls: Optional[str] = None
    func: Optional[ast.AST] = None     # FunctionDef đang đứng, None nếu cấp module
    line: int = 10 ** 9                # chỉ xét phép gán trước dòng này (trong hàm)
    depth: int = 0

    def at(self, module: ModuleInfo, cls: Optional[str], func: Optional[ast.AST], line: int) -> "Ctx":
        return Ctx(self.index, module, self.env, cls, func, line, self.depth + 1)

    def step(self, line: int, note: Optional[str] = None) -> TraceStep:
        return TraceStep(file=self.module.path, line=line, quote=self.module.line(line), note=note)


# ---------------------------------------------------------------- tên đầy đủ
def canonical(expr: ast.AST, module: ModuleInfo) -> Optional[str]:
    """Tên đầy đủ của 1 biểu thức Name/Attribute theo import của module."""
    d = dotted(expr)
    if d is None:
        return None
    head, _, rest = d.partition(".")
    # import "a.b" ghi khoá đầy đủ: thử khớp dài nhất trước
    parts = d.split(".")
    for i in range(len(parts), 0, -1):
        key = ".".join(parts[:i])
        if key in module.imports:
            full = module.imports[key]
            tail = ".".join(parts[i:])
            return f"{full}.{tail}" if tail else full
    return d


# ---------------------------------------------------------------- tìm phép gán
def _params(func: ast.AST) -> set[str]:
    a = func.args
    names = [x.arg for x in a.posonlyargs + a.args + a.kwonlyargs]
    if a.vararg:
        names.append(a.vararg.arg)
    if a.kwarg:
        names.append(a.kwarg.arg)
    return set(names)


def _local_bindings(func: ast.AST, name: str, before: int) -> list[tuple[int, Optional[ast.expr], str]]:
    """Các lần gán `name` trong thân hàm trước dòng `before`: (dòng, giá trị, kiểu)."""
    out = []
    for node in ast.walk(func):
        if node is func:
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        ln = getattr(node, "lineno", 0)
        if ln >= before:
            continue
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    out.append((ln, node.value, "assign"))
                elif isinstance(t, (ast.Tuple, ast.List)) and any(
                        isinstance(e, ast.Name) and e.id == name for e in t.elts):
                    out.append((ln, None, "unpack"))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            if node.value is not None:
                out.append((ln, node.value, "assign"))
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            out.append((ln, None, "augassign"))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if isinstance(item.optional_vars, ast.Name) and item.optional_vars.id == name:
                    out.append((ln, item.context_expr, "with"))
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            tgt = node.target
            if any(isinstance(e, ast.Name) and e.id == name for e in ast.walk(tgt)):
                out.append((ln, None, "loop"))
        elif isinstance(node, ast.NamedExpr) and node.target.id == name:
            out.append((ln, node.value, "assign"))
    out.sort(key=lambda x: x[0])
    return out


def self_attr_bindings(module: ModuleInfo, cls: str, attr: str) -> list[tuple[FuncInfo, int, ast.expr]]:
    out = []
    for q, f in module.functions.items():
        if f.cls != cls:
            continue
        for node in ast.walk(f.node):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if (isinstance(t, ast.Attribute) and t.attr == attr and isinstance(t.value, ast.Name)
                            and t.value.id == "self" and node.value is not None):
                        out.append((f, node.lineno, node.value))
    return out


def _class_attr(module: ModuleInfo, cls: str, attr: str) -> Optional[tuple[int, ast.expr]]:
    c = module.classes.get(cls)
    if c is None:
        return None
    for stmt in c.body:
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                if isinstance(t, ast.Name) and t.id == attr:
                    return stmt.lineno, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == attr \
                and stmt.value is not None:
            return stmt.lineno, stmt.value
    return None


def _lookup_local_symbol(ctx: Ctx, full: str) -> Optional[tuple[ModuleInfo, str]]:
    hit = ctx.index.local(full)
    if hit is None:
        return None
    mod, rest = hit
    return mod, rest


# ---------------------------------------------------------------- đánh giá
def evaluate(expr: ast.AST, ctx: Ctx) -> Value:
    if ctx.depth > MAX_DEPTH:
        return _unres("vượt độ sâu phân giải")
    try:
        return _evaluate(expr, ctx)
    except RecursionError:  # pragma: no cover - phòng thủ
        return _unres("vượt độ sâu phân giải")


def _evaluate(expr: ast.AST, ctx: Ctx) -> Value:
    if isinstance(expr, ast.Constant):
        if isinstance(expr.value, (str, int)) and not isinstance(expr.value, bool):
            return Value("const", expr.value)
        if expr.value is None:
            return _unres("giá trị None")
        return _unres(f"hằng kiểu {type(expr.value).__name__}")

    if isinstance(expr, ast.JoinedStr):
        parts, trace = [], []
        for v in expr.values:
            if isinstance(v, ast.Constant):
                parts.append(str(v.value))
                continue
            sub = evaluate(v.value, ctx) if isinstance(v, ast.FormattedValue) else _unres("f-string lạ")
            if not sub.ok:
                return sub
            parts.append(str(sub.value))
            trace += sub.trace
        return Value("const", "".join(parts), trace)

    if isinstance(expr, ast.BinOp):
        left = evaluate(expr.left, ctx)
        if not left.ok:
            return left
        if isinstance(expr.op, ast.Add):
            right = evaluate(expr.right, ctx)
            if not right.ok:
                return right
            if isinstance(left.value, str) and isinstance(right.value, str):
                return Value("const", left.value + right.value, left.trace + right.trace)
            if isinstance(left.value, int) and isinstance(right.value, int):
                return Value("const", left.value + right.value, left.trace + right.trace)
            return _unres("cộng chuỗi với số")
        if isinstance(expr.op, ast.Mod) and isinstance(left.value, str):
            items = expr.right.elts if isinstance(expr.right, ast.Tuple) else [expr.right]
            vals, trace = [], list(left.trace)
            for it in items:
                v = evaluate(it, ctx)
                if not v.ok:
                    return v
                vals.append(v.value)
                trace += v.trace
            try:
                return Value("const", left.value % tuple(vals), trace)
            except (TypeError, ValueError):
                return _unres("định dạng % không khớp")
        return _unres("phép toán không hỗ trợ")

    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.Or):
        reasons = []
        for v in expr.values:
            sub = evaluate(v, ctx)
            if sub.ok:
                return sub
            if sub.kind == "opaque":
                return sub
            reasons.append(sub.reason)
        return _unres("; ".join(reasons))

    if isinstance(expr, ast.IfExp):
        a, b = evaluate(expr.body, ctx), evaluate(expr.orelse, ctx)
        if a.ok and b.ok and a.value == b.value:
            return a
        return _unres("địa chỉ chọn theo điều kiện")

    if isinstance(expr, ast.Dict):
        entries = {}
        for k, v in zip(expr.keys, expr.values):
            if isinstance(k, ast.Constant):
                entries[k.value] = v
        return Value("dict", entries, ctx=ctx)

    if isinstance(expr, (ast.Tuple, ast.List)):
        return Value("tuple", list(expr.elts), ctx=ctx)

    if isinstance(expr, ast.Subscript):
        return _eval_subscript(expr, ctx)

    if isinstance(expr, ast.Call):
        return _eval_call(expr, ctx)

    if isinstance(expr, ast.Name):
        return _eval_name(expr.id, ctx)

    if isinstance(expr, ast.Attribute):
        return _eval_attribute(expr, ctx)

    return _unres(f"biểu thức {type(expr).__name__} không hỗ trợ")


def _env_lookup(key: str, default: Optional[ast.AST], ctx: Ctx, line: int) -> Value:
    ev = ctx.env.get(key)
    if ev is not None and ev.from_secret:
        return _unres(f"env `{key}` lấy từ Secret ({ev.origin[7:]}), không đọc giá trị")
    if ev is not None and ev.value is not None:
        return Value("const", ev.value, [TraceStep(config=f"env:{key}", value=ev.value,
                                                   note=None if ev.origin == "env" else ev.origin)])
    if default is not None:
        d = evaluate(default, ctx)
        if d.ok:
            d.trace.insert(0, TraceStep(config=f"env:{key}", note="không có trong manifest, dùng giá trị mặc định"))
        return d
    return _unres(f"env `{key}` không có trong manifest của workload")


def _eval_subscript(expr: ast.Subscript, ctx: Ctx) -> Value:
    key_node = expr.slice
    base = canonical(expr.value, ctx.module)
    if base == "os.environ":
        if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str):
            return _env_lookup(key_node.value, None, ctx, expr.lineno)
        return _unres("tên biến env không phải hằng")
    container = evaluate(expr.value, ctx)
    if container.kind in ("unresolved", "opaque"):
        return container
    k = evaluate(key_node, ctx)
    if not k.ok:
        return _unres("khoá tra cứu không phải hằng")
    if container.kind == "dict":
        if k.value not in container.value:
            return _unres(f"khoá `{k.value}` không có trong dict")
        sub = evaluate(container.value[k.value], container.ctx)
        sub.trace = container.trace + sub.trace
        return sub
    if container.kind == "tuple" and isinstance(k.value, int):
        elts = container.value
        if -len(elts) <= k.value < len(elts):
            return evaluate(elts[k.value], container.ctx)
    if container.kind == "const" and isinstance(container.value, str) and isinstance(k.value, int):
        return _unres("cắt chuỗi")
    return _unres("tra cứu không hỗ trợ")


def _eval_call(expr: ast.Call, ctx: Ctx) -> Value:
    name = canonical(expr.func, ctx.module)
    if name in OPAQUE_CALLS:
        return _opaque(f"địa chỉ đến từ `{name}()`")
    if name == "getattr" and len(expr.args) >= 2 and not isinstance(expr.args[1], ast.Constant):
        return _opaque("`getattr` với tên động")
    if name in ENV_GET:
        if expr.args and isinstance(expr.args[0], ast.Constant) and isinstance(expr.args[0].value, str):
            default = expr.args[1] if len(expr.args) > 1 else next(
                (k.value for k in expr.keywords if k.arg == "default"), None)
            return _env_lookup(expr.args[0].value, default, ctx, expr.lineno)
        return _unres("tên biến env không phải hằng")
    if name in ("str", "int") and len(expr.args) == 1:
        v = evaluate(expr.args[0], ctx)
        if v.ok and name == "int":
            try:
                return Value("const", int(v.value), v.trace)
            except (TypeError, ValueError):
                return _unres("int() không chuyển được")
        if v.ok:
            return Value("const", str(v.value), v.trace)
        return v
    if isinstance(expr.func, ast.Attribute) and expr.func.attr == "format":
        base = evaluate(expr.func.value, ctx)
        if not (base.ok and isinstance(base.value, str)):
            return base if not base.ok else _unres("format trên giá trị không phải chuỗi")
        args, kwargs, trace = [], {}, list(base.trace)
        for a in expr.args:
            v = evaluate(a, ctx)
            if not v.ok:
                return v
            args.append(v.value)
            trace += v.trace
        for k in expr.keywords:
            if k.arg is None:
                return _unres("format với **kwargs")
            v = evaluate(k.value, ctx)
            if not v.ok:
                return v
            kwargs[k.arg] = v.value
            trace += v.trace
        try:
            return Value("const", base.value.format(*args, **kwargs), trace)
        except (IndexError, KeyError, ValueError):
            return _unres("format không khớp")
    if isinstance(expr.func, ast.Attribute) and expr.func.attr in ("rstrip", "strip", "lstrip", "lower") \
            and not expr.args:
        v = evaluate(expr.func.value, ctx)
        if v.ok and isinstance(v.value, str):
            return Value("const", getattr(v.value, expr.func.attr)(), v.trace)
        return v
    if name in CLIENT_CLASSES:
        return Value("ctor", (name, expr), ctx=ctx)
    if name == "urllib.request.Request":
        arg = expr.args[0] if expr.args else next((k.value for k in expr.keywords if k.arg == "url"), None)
        return evaluate(arg, ctx) if arg is not None else _unres("Request không có url")
    # hàm cục bộ không tham số, 1 return
    target = _local_function(name, ctx) if name else None
    if target is not None:
        mod, fi = target
        returns = [n for n in ast.walk(fi.node) if isinstance(n, ast.Return) and n.value is not None]
        positional = fi.node.args.args
        positional = positional[: len(positional) - len(fi.node.args.defaults)]
        required = [a.arg for a in positional if a.arg not in ("self", "cls")]
        if required:
            return _unres(f"giá trị trả về của `{fi.qualname}()` phụ thuộc tham số")
        if len(returns) == 1:
            sub = evaluate(returns[0].value, ctx.at(mod, fi.cls, fi.node, returns[0].lineno + 1))
            return sub.with_step(TraceStep(file=mod.path, line=returns[0].lineno, quote=mod.line(returns[0].lineno),
                                           symbol=fi.qualname))
        return _unres(f"`{fi.qualname}()` có {len(returns)} lệnh return")
    return _unres(f"giá trị trả về từ lời gọi `{ast.unparse(expr.func)}()`")


def _local_function(name: str, ctx: Ctx) -> Optional[tuple[ModuleInfo, FuncInfo]]:
    if name in ctx.module.functions:
        return ctx.module, ctx.module.functions[name]
    if name.startswith("self.") and ctx.cls:
        q = f"{ctx.cls}.{name[5:]}"
        if q in ctx.module.functions:
            return ctx.module, ctx.module.functions[q]
    hit = ctx.index.local(name)
    if hit:
        mod, rest = hit
        if rest in mod.functions:
            return mod, mod.functions[rest]
    return None


def _eval_name(name: str, ctx: Ctx) -> Value:
    full = canonical(ast.Name(id=name), ctx.module)
    if full in OPAQUE_NAMES:
        return _opaque(f"địa chỉ đến từ `{full}`")
    if ctx.func is not None:
        binds = _local_bindings(ctx.func, name, ctx.line)
        if binds:
            ln, value, how = binds[-1]
            if value is None:
                return _unres(f"`{name}` gán qua {how}")
            sub = evaluate(value, ctx.at(ctx.module, ctx.cls, ctx.func, ln))
            return sub.with_step(ctx.step(ln))
        if name in _params(ctx.func):
            fname = getattr(ctx.func, "name", "?")
            return _unres(f"tham số `{name}` của hàm `{fname}`")
    if name in ctx.module.assigns:
        values = ctx.module.assigns[name]
        lines = ctx.module.assign_lines[name]
        sub = evaluate(values[-1], ctx.at(ctx.module, None, None, 10 ** 9))
        note = None if len(values) == 1 else f"gán {len(values)} lần ở cấp module, lấy lần cuối"
        return sub.with_step(ctx.step(lines[-1], note))
    if name in ctx.module.imports:
        full = ctx.module.imports[name]
        hit = _lookup_local_symbol(ctx, full)
        if hit:
            mod, rest = hit
            if rest and "." not in rest and rest in mod.assigns:
                sub = evaluate(mod.assigns[rest][-1], ctx.at(mod, None, None, 10 ** 9))
                return sub.with_step(TraceStep(file=mod.path, line=mod.assign_lines[rest][-1],
                                               quote=mod.line(mod.assign_lines[rest][-1])))
        return _unres(f"`{name}` import từ `{full}`")
    return _unres(f"không tìm thấy phép gán cho `{name}`")


def _eval_attribute(expr: ast.Attribute, ctx: Ctx) -> Value:
    full = canonical(expr, ctx.module)
    if full in OPAQUE_NAMES or (full and any(full.startswith(p + ".") for p in OPAQUE_NAMES)):
        return _opaque(f"địa chỉ đến từ `{full}`")
    if isinstance(expr.value, ast.Name) and expr.value.id == "self" and ctx.cls:
        binds = self_attr_bindings(ctx.module, ctx.cls, expr.attr)
        distinct = {ast.dump(v) for _, _, v in binds}
        if len(distinct) == 1:
            fi, ln, value = binds[0]
            sub = evaluate(value, ctx.at(ctx.module, ctx.cls, fi.node, ln))
            return sub.with_step(ctx.step(ln))
        if len(distinct) > 1:
            return _unres(f"`self.{expr.attr}` gán ở {len(binds)} nơi")
        ca = _class_attr(ctx.module, ctx.cls, expr.attr)
        if ca:
            ln, value = ca
            return evaluate(value, ctx.at(ctx.module, ctx.cls, None, 10 ** 9)).with_step(ctx.step(ln))
        return _unres(f"không tìm thấy phép gán `self.{expr.attr}`")
    # Lớp.THUỘC_TÍNH hoặc module_cục_bộ.TÊN
    if isinstance(expr.value, ast.Name):
        base = expr.value.id
        if base in ctx.module.classes:
            ca = _class_attr(ctx.module, base, expr.attr)
            if ca:
                ln, value = ca
                return evaluate(value, ctx.at(ctx.module, base, None, 10 ** 9)).with_step(ctx.step(ln))
    if full:
        hit = _lookup_local_symbol(ctx, full)
        if hit:
            mod, rest = hit
            if rest in mod.assigns:
                ln = mod.assign_lines[rest][-1]
                sub = evaluate(mod.assigns[rest][-1], ctx.at(mod, None, None, 10 ** 9))
                return sub.with_step(TraceStep(file=mod.path, line=ln, quote=mod.line(ln)))
            if "." in rest:
                cls, attr = rest.split(".", 1)
                ca = _class_attr(mod, cls, attr) if cls in mod.classes else None
                if ca:
                    ln, value = ca
                    return evaluate(value, ctx.at(mod, cls, None, 10 ** 9)).with_step(
                        TraceStep(file=mod.path, line=ln, quote=mod.line(ln)))
    return _unres(f"thuộc tính `{ast.unparse(expr)}` không phân giải được")


# ---------------------------------------------------------------- instance của client
def instance_class(expr: ast.AST, ctx: Ctx) -> Optional[tuple[str, Optional[ast.Call], Ctx]]:
    """Nếu `expr` là instance của 1 lớp client (requests.Session, httpx.Client, socket.socket),
    trả (tên lớp, lời gọi khởi tạo, ngữ cảnh của lời gọi đó)."""
    if isinstance(expr, ast.Call):
        name = canonical(expr.func, ctx.module)
        return (name, expr, ctx) if name in CLIENT_CLASSES else None
    v = evaluate(expr, ctx)
    if v.kind == "ctor":
        name, call = v.value
        return name, call, v.ctx
    return None


# ---------------------------------------------------------------- địa chỉ -> đích
_DEFAULT_PORT = {"http": 80, "https": 443, "redis": 6379, "rediss": 6379, "postgresql": 5432, "postgres": 5432}


def _norm_host(host: str, default_ns: str, cluster: Optional[ClusterInfo]) -> tuple[str, Optional[str], bool]:
    """(service, namespace, có vẻ trong cụm)."""
    h = host.lower().rstrip(".")
    try:
        ipaddress.ip_address(h)
        return h, None, False
    except ValueError:
        pass
    for suffix in (".svc.cluster.local", ".svc"):
        if h.endswith(suffix):
            name, _, ns = h[: -len(suffix)].partition(".")
            return name, ns or default_ns, True
    parts = h.split(".")
    if len(parts) == 1:
        return h, default_ns, True
    if len(parts) == 2:
        if cluster is not None and cluster.has_catalog:
            if (parts[1], parts[0]) in cluster.services:
                return parts[0], parts[1], True
            return h, None, False
        return parts[0], parts[1], True
    return h, None, False


def parse_address(kind: str, raw: str) -> tuple[Optional[str], Optional[int], str]:
    """(host, cổng, lý do lỗi) từ chuỗi địa chỉ."""
    s = raw.strip()
    if kind == KIND_POSTGRES and "://" not in s:
        kv = dict(re.findall(r"(\w+)\s*=\s*'?([^\s']+)'?", s))
        if "host" in kv:
            try:
                return kv["host"], int(kv.get("port", 5432)), ""
            except ValueError:
                return kv["host"], None, "cổng không phải số"
        return None, None, "DSN không có host"
    if kind == KIND_GRPC:
        s = re.sub(r"^(dns:(///)?|ipv4:|ipv6:)", "", s)
        if "://" in s:
            s = s.split("://", 1)[1]
        host, _, port = s.rpartition(":")
        if not host:
            return s, None, "không có cổng"
        try:
            return host, int(port), ""
        except ValueError:
            return host, None, "cổng không phải số"
    if "://" not in s:
        s = ("http://" if kind == KIND_HTTP else "tcp://") + s
    try:
        u = urlsplit(s)
        port = u.port
    except ValueError:
        return None, None, "URL không hợp lệ"
    if u.scheme == "unix":
        return None, None, "socket unix, không qua mạng"
    if not u.hostname:
        return None, None, "URL không có host"
    if port is None:
        port = _DEFAULT_PORT.get(u.scheme)
        if port is None and kind == KIND_REDIS:
            port = 6379
        if port is None and kind == KIND_POSTGRES:
            port = 5432
    return u.hostname, port, ""


def make_target(kind: str, host: str, port: Optional[int], default_ns: str,
                cluster: Optional[ClusterInfo]) -> Target:
    service, ns, _ = _norm_host(host, default_ns, cluster)
    in_cluster = port_known = None
    if cluster is not None and cluster.has_catalog:
        ports = cluster.service_ports(ns, service) if ns else None
        in_cluster = ports is not None
        port_known = (port in ports) if (ports is not None and port is not None) else (False if in_cluster else None)
    return Target(host=host, service=service, namespace=ns, port=port, protocol=PROTOCOL_OF_KIND[kind],
                  in_cluster=in_cluster, port_known=port_known)


__all__ = [
    "Ctx", "Value", "evaluate", "canonical", "instance_class", "parse_address", "make_target",
    "self_attr_bindings", "CLIENT_CLASSES", "KIND_SOCKET",
]
