"""Tìm điểm gọi mạng bằng AST và phân giải đích (TIER2_AGENT_V2.md mục 3.1, 3.2).

Điểm gọi gRPC là chỗ tạo channel (`grpc.insecure_channel(addr)`), vì địa chỉ nằm ở đó;
lời gọi method trên Stub không mang địa chỉ. File stub `*_pb2*.py` đã bị loại ở bước
dựng chỉ mục nên không bao giờ thành điểm gọi.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Optional

from .k8s_targets import ClusterInfo, EnvValue
from .models import (
    KIND_GRPC,
    KIND_HTTP,
    KIND_POSTGRES,
    KIND_REDIS,
    KIND_SOCKET,
    OPAQUE,
    RESOLVED,
    UNRESOLVED,
    CallSite,
)
from .resolve import Ctx, Value, canonical, evaluate, instance_class, make_target, parse_address
from .source_index import ModuleInfo, ScopedVisitor, ServiceIndex

HTTP_VERBS = ("get", "post", "put", "delete", "patch", "head", "options")


@dataclass(frozen=True)
class Arg:
    pos: Optional[int] = None
    kws: tuple[str, ...] = ()


@dataclass(frozen=True)
class ApiSpec:
    kind: str
    url: Optional[Arg] = None        # 1 chuỗi địa chỉ đầy đủ
    host: Optional[Arg] = None       # hoặc host + port rời
    port: Optional[Arg] = None
    pair: Optional[Arg] = None       # hoặc tuple (host, port) như socket
    default_port: Optional[int] = None
    base_url_kw: Optional[str] = None  # instance có base_url (httpx.Client)


def _registry() -> dict[str, ApiSpec]:
    r: dict[str, ApiSpec] = {}
    url0 = Arg(0, ("url",))
    for verb in HTTP_VERBS:
        for prefix in ("requests", "requests.api", "requests.Session", "requests.sessions.Session"):
            r[f"{prefix}.{verb}"] = ApiSpec(KIND_HTTP, url=url0)
        r[f"httpx.{verb}"] = ApiSpec(KIND_HTTP, url=url0)
        for cls in ("httpx.Client", "httpx.AsyncClient"):
            r[f"{cls}.{verb}"] = ApiSpec(KIND_HTTP, url=url0, base_url_kw="base_url")
    for prefix in ("requests", "requests.api", "requests.Session", "requests.sessions.Session"):
        r[f"{prefix}.request"] = ApiSpec(KIND_HTTP, url=Arg(1, ("url",)))
    r["httpx.request"] = ApiSpec(KIND_HTTP, url=Arg(1, ("url",)))
    r["httpx.stream"] = ApiSpec(KIND_HTTP, url=Arg(1, ("url",)))
    for cls in ("httpx.Client", "httpx.AsyncClient"):
        r[f"{cls}.request"] = ApiSpec(KIND_HTTP, url=Arg(1, ("url",)), base_url_kw="base_url")
        r[f"{cls}.stream"] = ApiSpec(KIND_HTTP, url=Arg(1, ("url",)), base_url_kw="base_url")
    r["urllib.request.urlopen"] = ApiSpec(KIND_HTTP, url=url0)

    for name in ("grpc.insecure_channel", "grpc.secure_channel", "grpc.aio.insecure_channel",
                 "grpc.aio.secure_channel"):
        r[name] = ApiSpec(KIND_GRPC, url=Arg(0, ("target",)))

    for name in ("redis.from_url", "redis.Redis.from_url", "redis.StrictRedis.from_url",
                 "redis.client.Redis.from_url", "redis.asyncio.from_url", "redis.asyncio.Redis.from_url",
                 "redis.ConnectionPool.from_url"):
        r[name] = ApiSpec(KIND_REDIS, url=Arg(0, ("url",)))
    for name in ("redis.Redis", "redis.StrictRedis", "redis.client.Redis", "redis.asyncio.Redis"):
        r[name] = ApiSpec(KIND_REDIS, host=Arg(0, ("host",)), port=Arg(1, ("port",)), default_port=6379)

    for name in ("psycopg.connect", "psycopg2.connect", "psycopg.Connection.connect",
                 "psycopg.AsyncConnection.connect", "asyncpg.connect", "asyncpg.create_pool",
                 "psycopg_pool.ConnectionPool", "psycopg2.pool.SimpleConnectionPool"):
        r[name] = ApiSpec(KIND_POSTGRES, url=Arg(0, ("conninfo", "dsn")), host=Arg(None, ("host",)),
                          port=Arg(None, ("port",)), default_port=5432)

    r["socket.create_connection"] = ApiSpec(KIND_SOCKET, pair=Arg(0, ("address",)))
    r["socket.socket.connect"] = ApiSpec(KIND_SOCKET, pair=Arg(0, ("address",)))
    r["socket.socket.connect_ex"] = ApiSpec(KIND_SOCKET, pair=Arg(0, ("address",)))
    return r


API = _registry()


def _arg(call: ast.Call, spec: Optional[Arg]) -> Optional[ast.expr]:
    if spec is None:
        return None
    for k in call.keywords:
        if k.arg in spec.kws:
            return k.value
    if spec.pos is not None and len(call.args) > spec.pos and not isinstance(call.args[spec.pos], ast.Starred):
        return call.args[spec.pos]
    return None


def callee(call: ast.Call, ctx: Ctx) -> tuple[Optional[str], Optional[tuple]]:
    """(tên API khớp registry, thông tin instance nếu là phương thức của client)."""
    name = canonical(call.func, ctx.module)
    if name in API:
        return name, None
    if isinstance(call.func, ast.Attribute):
        inst = instance_class(call.func.value, ctx)
        if inst is not None:
            cls, ctor, ctor_ctx = inst
            full = f"{cls}.{call.func.attr}"
            if full in API:
                return full, (ctor, ctor_ctx)
    return None, None


class _Finder(ScopedVisitor):
    def __init__(self, index: ServiceIndex, module: ModuleInfo, env: dict[str, EnvValue],
                 cluster: Optional[ClusterInfo], namespace: str) -> None:
        super().__init__()
        self.index, self.module, self.env = index, module, env
        self.cluster, self.namespace = cluster, namespace
        self.sites: list[CallSite] = []

    def _ctx(self, line: int) -> Ctx:
        func = self.func_stack[-1] if self.func_stack else None
        cls = self.class_stack[-1] if self.class_stack else None
        return Ctx(self.index, self.module, self.env, cls, func, line)

    def visit_Call(self, node: ast.Call) -> None:
        ctx = self._ctx(node.lineno)
        name, inst = callee(node, ctx)
        if name is not None:
            self.sites.append(self._site(node, name, API[name], ctx, inst))
        self.generic_visit(node)

    # ------------------------------------------------------------ dựng CallSite
    def _site(self, call: ast.Call, name: str, spec: ApiSpec, ctx: Ctx, inst: Optional[tuple]) -> CallSite:
        site = CallSite(service=self.index.service, file=self.module.path, line=call.lineno,
                        end_line=getattr(call, "end_lineno", call.lineno) or call.lineno,
                        function=self.qualname, kind=spec.kind, api=name,
                        quote=self.module.line(call.lineno), address_expr="", in_test=self.module.is_test)
        url_expr, url_ctx = _arg(call, spec.url), ctx
        if spec.base_url_kw and inst is not None:
            ctor, ctor_ctx = inst
            base = next((k.value for k in ctor.keywords if k.arg == spec.base_url_kw), None)
            if base is not None and not _looks_absolute(url_expr, ctx):
                url_expr, url_ctx = base, ctor_ctx
        if url_expr is not None:
            site.address_expr = ast.unparse(url_expr)
            v = evaluate(url_expr, url_ctx)
            self._apply_url(site, v)
            return site
        if spec.pair is not None:
            pair_expr = _arg(call, spec.pair)
            if pair_expr is None:
                return _fail(site, UNRESOLVED, "không có đối số địa chỉ")
            site.address_expr = ast.unparse(pair_expr)
            v = evaluate(pair_expr, ctx)
            if v.kind != "tuple" or len(v.value) < 2:
                return _fail(site, _status(v), v.reason or "địa chỉ socket không phải tuple (host, port)")
            return self._apply_host_port(site, evaluate(v.value[0], v.ctx), evaluate(v.value[1], v.ctx),
                                         None, v.trace)
        host_expr, port_expr = _arg(call, spec.host), _arg(call, spec.port)
        if host_expr is None:
            return _fail(site, UNRESOLVED, "không có host (thư viện dùng localhost mặc định)")
        site.address_expr = ast.unparse(host_expr) + (f", port={ast.unparse(port_expr)}" if port_expr else "")
        hv = evaluate(host_expr, ctx)
        pv = evaluate(port_expr, ctx) if port_expr is not None else None
        return self._apply_host_port(site, hv, pv, spec.default_port, [])

    def _apply_url(self, site: CallSite, v: Value) -> None:
        site.address_trace = list(v.trace)
        if not v.ok:
            _fail(site, _status(v), v.reason)
            return
        if not isinstance(v.value, str):
            _fail(site, UNRESOLVED, "địa chỉ không phải chuỗi")
            return
        host, port, err = parse_address(site.kind, v.value)
        if host is None:
            _fail(site, UNRESOLVED, f"{err}: {v.value!r}")
            return
        site.target = make_target(site.kind, host, port, self.namespace, self.cluster)
        site.status = RESOLVED

    def _apply_host_port(self, site: CallSite, hv: Value, pv: Optional[Value], default_port: Optional[int],
                         trace: list) -> CallSite:
        site.address_trace = list(trace) + list(hv.trace) + (list(pv.trace) if pv else [])
        if not hv.ok:
            return _fail(site, _status(hv), hv.reason)
        port = default_port
        if pv is not None:
            if not pv.ok:
                return _fail(site, _status(pv), pv.reason)
            try:
                port = int(pv.value)
            except (TypeError, ValueError):
                return _fail(site, UNRESOLVED, "cổng không phải số")
        site.target = make_target(site.kind, str(hv.value), port, self.namespace, self.cluster)
        site.status = RESOLVED
        return site


def _looks_absolute(expr: Optional[ast.expr], ctx: Ctx) -> bool:
    if expr is None:
        return False
    v = evaluate(expr, ctx)
    return v.ok and isinstance(v.value, str) and "://" in v.value


def _status(v: Value) -> str:
    return OPAQUE if v.kind == "opaque" else UNRESOLVED


def _fail(site: CallSite, status: str, reason: str) -> CallSite:
    site.status = status
    site.reason = reason
    site.target = None
    return site


def find_call_sites(index: ServiceIndex, env: dict[str, EnvValue], cluster: Optional[ClusterInfo],
                    namespace: str) -> list[CallSite]:
    sites: list[CallSite] = []
    for m in index.iter_modules():
        f = _Finder(index, m, env, cluster, namespace)
        f.visit(m.tree)
        sites.extend(f.sites)
    sites.sort(key=lambda s: (s.file, s.line))
    return sites
