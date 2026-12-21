"""Bộ kiểm E1–E4 tất định (TIER2_AGENT_V2.md mục 5). Không dùng LLM.

E1 trích dẫn có thật · E2 đúng là lời gọi mạng · E3 chạy được từ điểm vào · E4 khớp cấu hình.
Mỗi mức trả PASS / FAIL / UNKNOWN. UNKNOWN không bao giờ bị quy về FAIL.

`static_dead` chỉ True khi ĐỒ THỊ TĨNH khẳng định điểm gọi là code chết (module không
được import, hàm không ai nhắc tới). Chứng cứ của agent không bao giờ làm static_dead=True:
agent không chứng minh được điều phủ định.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Optional

from ..static.call_graph import _Resolver
from ..static.k8s_targets import ClusterInfo
from ..static.models import FAIL, PASS, RESOLVED, UNKNOWN, CallSite, Target
from ..static.resolve import make_target, parse_address
from ..static.scan import ServiceScan
from ..static.source_index import ModuleInfo, _is_main_guard
from .evidence import CALLS, ConfigStep, Evidence, Question, Step, Q_UNRESOLVED_SITE

LINE_TOLERANCE = 2
_KIND_OF_PROTOCOL = {"HTTP": "HTTP", "GRPC": "GRPC", "TCP": "SOCKET"}


@dataclass
class Check:
    status: str
    detail: str = ""

    def to_dict(self) -> dict:
        return {"status": self.status, "detail": self.detail}


@dataclass
class Verification:
    source: str                     # "static" / "agent"
    e1: Check
    e2: Check
    e3: Check
    e4: Check
    destination: Optional[tuple] = None    # (namespace, service, port, protocol)
    site_ids: list[str] = field(default_factory=list)
    static_dead: bool = False
    question_id: Optional[str] = None

    def checks(self) -> dict[str, Check]:
        return {"E1": self.e1, "E2": self.e2, "E3": self.e3, "E4": self.e4}

    def to_dict(self) -> dict:
        return {"source": self.source, "question_id": self.question_id, "destination": self.destination,
                "site_ids": self.site_ids, "static_dead": self.static_dead,
                **{k: v.to_dict() for k, v in self.checks().items()}}


def _worst(*statuses: str) -> str:
    if FAIL in statuses:
        return FAIL
    if UNKNOWN in statuses:
        return UNKNOWN
    return PASS


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- E4 dùng chung
def catalog_check(target: Target, cluster: Optional[ClusterInfo]) -> Check:
    if cluster is None or not cluster.has_catalog or target.in_cluster is None:
        return Check(UNKNOWN, "không có danh mục Service để đối chiếu")
    if target.namespace is None:
        if target.host in cluster.service_entry_hosts:
            return Check(PASS, f"host ngoài `{target.host}` có ServiceEntry")
        return Check(UNKNOWN, f"host ngoài cụm `{target.host}`, không có ServiceEntry")
    if not target.in_cluster:
        return Check(FAIL, f"không có Service `{target.service}.{target.namespace}`")
    if target.port_known is False:
        return Check(FAIL, f"cổng {target.port} không có trong Service `{target.service}`")
    if target.port is None:
        return Check(UNKNOWN, "không biết cổng")
    return Check(PASS, f"Service `{target.service}.{target.namespace}` có cổng {target.port}")


# ---------------------------------------------------------------- cạnh từ máy quét
def verify_static_site(site: CallSite, cluster: Optional[ClusterInfo]) -> Verification:
    """Điểm gọi RESOLVED của [S]: E1/E2 đạt theo cấu tạo, E3 lấy từ đồ thị tĩnh."""
    if site.status != RESOLVED or site.target is None:
        raise ValueError(f"{site.site_id} chưa phân giải được đích")
    t = site.target
    r = site.reachability
    return Verification(
        source="static",
        e1=Check(PASS, "trích từ AST"),
        e2=Check(PASS, f"`{site.api}` ở {site.file}:{site.line}"),
        e3=Check(r.status, r.reason),
        e4=catalog_check(t, cluster),
        destination=(t.namespace, t.service, t.port, t.protocol),
        site_ids=[site.site_id],
        static_dead=r.status == FAIL,
    )


# ---------------------------------------------------------------- chứng cứ của agent
_TEXT_SUFFIXES = {".py", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".env", ".properties",
                  ".txt", ".md"}


def _safe_module(scan: ServiceScan, rel: str) -> Optional[ModuleInfo]:
    """Module Python trong chỉ mục, hoặc 1 file văn bản khác (config.yaml, .ini...) trong source của
    service (22/12: agent trích config.yaml đúng nhưng E1 cũ chỉ tìm trong file .py)."""
    p = PurePosixPath(rel.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts:
        return None
    m = scan.index.by_path.get(str(p))
    if m is not None:
        return m
    if p.suffix not in _TEXT_SUFFIXES:
        return None
    root = Path(scan.root).resolve()
    full = (root / str(p)).resolve()
    if not str(full).startswith(str(root)) or not full.is_file() or full.stat().st_size > 256 * 1024:
        return None
    return ModuleInfo(name=str(p), path=str(p), lines=full.read_text(encoding="utf-8", errors="replace").splitlines(),
                      tree=ast.Module(body=[], type_ignores=[]), is_test=False)


_LINE_PREFIX = re.compile(r"^\s*\d+\|\s?", re.M)


def _clean_quote(q: str) -> str:
    """Bỏ tiền tố số dòng `   12| ` mà agent chép nhầm từ output của read_file; nội dung vẫn phải khớp nguyên văn."""
    return _LINE_PREFIX.sub("", q)


def _locate(scan: ServiceScan, step: Step) -> Optional[tuple[ModuleInfo, int]]:
    m = _safe_module(scan, step.file)
    if m is None:
        return None
    want = _norm(_clean_quote(step.quote))
    if not want:
        return None
    for delta in sorted(range(-LINE_TOLERANCE, LINE_TOLERANCE + 1), key=abs):
        ln = step.line + delta
        if 1 <= ln <= len(m.lines):
            # cho phép trích 1 phần dòng, hoặc nhiều dòng liền nhau
            window = _norm(" ".join(m.lines[ln - 1: ln - 1 + max(1, step.quote.count("\n") + 1)]))
            if want in window:
                return m, ln
    return None


def check_e1(ev: Evidence, scan: ServiceScan) -> tuple[Check, dict[int, tuple[ModuleInfo, int]]]:
    located: dict[int, tuple[ModuleInfo, int]] = {}
    quotes = ev.quotes()
    if not quotes:
        return Check(FAIL, "không có trích dẫn nào"), located
    missing = []
    for i, s in enumerate(quotes):
        hit = _locate(scan, s)
        if hit is None:
            missing.append(f"{s.file}:{s.line}")
        else:
            located[i] = hit
    if missing:
        return Check(FAIL, f"trích dẫn không khớp source: {', '.join(missing[:5])}"), located
    return Check(PASS, f"{len(quotes)} trích dẫn khớp"), located


def enclosing(m: ModuleInfo, line: int) -> str:
    """Qualname hàm chứa dòng (kể cả dòng decorator), "<main>" hoặc "<module>"."""
    best, best_span = "<module>", None
    for q, f in m.functions.items():
        node = f.node
        start = min([node.lineno] + [d.lineno for d in node.decorator_list])
        end = getattr(node, "end_lineno", node.lineno)
        if start <= line <= end:
            span = end - start
            if best_span is None or span < best_span:
                best, best_span = q, span
    if best == "<module>":
        for stmt in m.tree.body:
            if isinstance(stmt, ast.If) and _is_main_guard(stmt.test) and stmt.lineno <= line <= stmt.end_lineno:
                return "<main>"
    return best


def _body_owner(m: ModuleInfo, qn: str):
    f = m.functions.get(qn)
    return (f.node, f.cls) if f else (None, None)


def _targets_at(scan: ServiceScan, m: ModuleInfo, qn: str, line: int) -> set:
    owner, cls = _body_owner(m, qn)
    scope = owner if owner is not None else m.tree
    nodes = [n for n in ast.walk(scope)
             if isinstance(n, (ast.Call, ast.Name, ast.Attribute))
             and getattr(n, "lineno", 0) <= line <= (getattr(n, "end_lineno", None) or getattr(n, "lineno", 0))]
    return {t for t, _, _ in _Resolver(scan.index).targets(m, cls, owner, nodes)}


def _site_near(scan: ServiceScan, m: ModuleInfo, line: int) -> Optional[CallSite]:
    best = None
    for s in scan.call_sites:
        if s.file == m.path and abs(s.line - line) <= LINE_TOLERANCE:
            if best is None or abs(s.line - line) < abs(best.line - line):
                best = s
    return best


WRAPPER_DEPTH = 4


def _reachable_from(scan: ServiceScan, start: set) -> set:
    """Các hàm gọi được từ tập `start`, đi sâu tối đa WRAPPER_DEPTH tầng (đồ thị gọi tĩnh)."""
    res = _Resolver(scan.index)
    seen, frontier = set(start), set(start)
    for _ in range(WRAPPER_DEPTH):
        nxt = set()
        for mod_name, qn in frontier:
            mod = scan.index.modules.get(mod_name)
            f = mod.functions.get(qn) if mod else None
            if f is None:
                continue
            for t, _, _ in res.targets(mod, f.cls, f.node, f.node.body):
                if t not in seen:
                    seen.add(t)
                    nxt.add(t)
        frontier = nxt
    return seen


def check_e2(ev: Evidence, q: Question, scan: ServiceScan) -> tuple[Check, Optional[CallSite]]:
    if ev.call_site is None:
        return Check(FAIL, "không chỉ ra điểm gọi"), None
    m = _safe_module(scan, ev.call_site[0])
    if m is None:
        return Check(FAIL, f"file `{ev.call_site[0]}` không thuộc source của service"), None
    site = _site_near(scan, m, ev.call_site[1])
    via = ""
    if site is None and m.name in scan.index.modules:
        # lời gọi wrapper: dòng này gọi (trực tiếp hoặc qua tối đa WRAPPER_DEPTH tầng hàm) tới hàm chứa
        # điểm gọi mạng (22/12: helper 2 tầng post_json -> _send -> requests.request).
        qn = enclosing(m, ev.call_site[1])
        reach = _reachable_from(scan, _targets_at(scan, m, qn, ev.call_site[1]))
        cands = [s for s in scan.call_sites if (scan.index.by_path[s.file].name, s.function) in reach]
        cands.sort(key=lambda s: s.site_id != q.site_id)
        if cands:
            site, via = cands[0], f" (qua wrapper `{cands[0].function}`)"
    if site is None:
        return Check(FAIL, f"{ev.call_site[0]}:{ev.call_site[1]} không phải lời gọi mạng đã biết"), None
    if site.in_test:
        return Check(FAIL, "điểm gọi nằm trong file test"), site
    if q.kind == Q_UNRESOLVED_SITE and q.site_id and site.site_id != q.site_id and not via:
        return Check(FAIL, f"không phải điểm gọi được hỏi ({q.site_id})"), site
    if ev.protocol and site.protocol != ev.protocol:
        return Check(FAIL, f"giao thức khai báo {ev.protocol} khác API `{site.api}` ({site.protocol})"), site
    if site.status == RESOLVED and site.target and ev.destination_service \
            and site.target.service != ev.destination_service:
        return Check(FAIL, f"máy quét đã phân giải điểm gọi ra `{site.target.service}`"), site
    return Check(PASS, f"`{site.api}` ở {site.file}:{site.line}{via}"), site


def check_e3(ev: Evidence, scan: ServiceScan, located: dict[int, tuple[ModuleInfo, int]],
             site: Optional[CallSite]) -> Check:
    if not ev.chain:
        return Check(FAIL, "không có chuỗi gọi")
    if any(i not in located for i in range(len(ev.chain))):
        return Check(FAIL, "chuỗi gọi có trích dẫn sai (E1)")
    nodes = []
    for i in range(len(ev.chain)):
        m, ln = located[i]
        nodes.append((m, ln, enclosing(m, ln)))
    m_last, ln_last, _ = nodes[-1]
    # Bước cuối phải là điểm gọi agent khai báo HOẶC điểm gọi mạng thật mà E2 đã khớp
    # (agent hay khai dòng gọi wrapper làm call_site rồi lần chuỗi tới lời gọi mạng bên trong).
    ends = []
    if ev.call_site:
        ends.append((ev.call_site[0], ev.call_site[1]))
    if site is not None:
        ends.append((site.file, site.line))
    if ends and not any(m_last.path == f and abs(ln_last - ln) <= LINE_TOLERANCE for f, ln in ends):
        return Check(FAIL, "chuỗi gọi không kết thúc ở điểm gọi")
    m0, _, q0 = nodes[0]
    start = scan.graph.reachability(m0.name, q0)
    status = start.status
    if status == FAIL:
        return Check(FAIL, f"bước đầu `{q0}` không chạy được: {start.reason}")
    details = [f"bắt đầu ở `{q0}`: {start.reason}"]
    for (ma, la, qa), (mb, lb, qb) in zip(nodes, nodes[1:]):
        if (ma.name, qa) == (mb.name, qb):
            continue
        if (mb.name, qb) in _targets_at(scan, ma, qa, la):
            continue
        name = qb.rsplit(".", 1)[-1]
        if re.search(rf"\b{re.escape(name)}\b", ma.line(la)):
            status = _worst(status, UNKNOWN)
            details.append(f"{ma.path}:{la} nhắc `{name}` nhưng không lần được tĩnh")
        else:
            return Check(FAIL, f"{ma.path}:{la} (`{qa}`) không gọi `{qb}`")
    if site is not None and site.reachability.status == FAIL:
        return Check(FAIL, f"đồ thị tĩnh: {site.reachability.reason}")
    return Check(status, "; ".join(details))


def _host_service(raw: str, protocol: Optional[str]) -> Optional[str]:
    kinds = ["HTTP", "GRPC", "REDIS", "POSTGRES"] if protocol in (None, "TCP") else [protocol]
    for k in kinds:
        host, _, _ = parse_address(k, raw)
        if host:
            return host.split(".")[0].lower()
    return None


def check_e4(ev: Evidence, scan: ServiceScan, cluster: Optional[ClusterInfo]) -> Check:
    dest = (ev.destination_service or "").lower()
    grounded = Check(UNKNOWN, "không có đường đi của địa chỉ")
    if ev.address_trace:
        last = ev.address_trace[-1]
        if isinstance(last, ConfigStep):
            key_kind, _, key = last.config.partition(":")
            entries = [(k, v) for k, v in scan.env.items()
                       if (key_kind == "env" and k == key) or v.origin == f"configmap:{key}"]
            if not entries:
                grounded = Check(FAIL, f"`{last.config}` không có trong manifest của workload")
            elif entries[0][1].from_secret or entries[0][1].value is None:
                grounded = Check(UNKNOWN, f"`{last.config}` lấy từ Secret, không đối chiếu giá trị")
            else:
                actual = _host_service(entries[0][1].value, ev.protocol)
                if actual and actual == dest.split(".")[0]:
                    grounded = Check(PASS, f"`{last.config}` trỏ tới `{actual}`")
                else:
                    grounded = Check(FAIL, f"`{last.config}` trỏ tới `{actual}`, không phải `{dest}`")
        else:
            # hằng địa chỉ có thể trải nhiều dòng (dict, YAML host/port): bước nào trong đường đi địa chỉ
            # chứa tên đích (trích dẫn đã qua E1) thì coi là có căn cứ
            hit = next((st for st in reversed(ev.address_trace) if isinstance(st, Step)
                        and dest and dest.split(".")[0] in _clean_quote(st.quote).lower()), None)
            if hit is not None:
                grounded = Check(PASS, f"hằng địa chỉ ở {hit.file}:{hit.line}")
            else:
                grounded = Check(UNKNOWN, f"đường đi địa chỉ không có bước nào chứa tên đích `{dest}`")
    if not dest:
        return Check(FAIL, "không có đích")
    target = make_target(_KIND_OF_PROTOCOL.get(ev.protocol or "TCP", "SOCKET"), dest, ev.port,
                         ev.destination_namespace or scan.namespace, cluster)
    cat = catalog_check(target, cluster)
    status = _worst(grounded.status, cat.status)
    return Check(status, f"{grounded.detail}; {cat.detail}")


def verify_evidence(ev: Evidence, q: Question, scan: ServiceScan, cluster: Optional[ClusterInfo]) -> Verification:
    e1, located = check_e1(ev, scan)
    if ev.verdict != CALLS:
        na = Check(UNKNOWN, f"verdict {ev.verdict}: không có khẳng định để kiểm")
        return Verification("agent", e1, na, na, na, question_id=q.question_id)
    e2, site = check_e2(ev, q, scan)
    e3 = check_e3(ev, scan, located, site)
    e4 = check_e4(ev, scan, cluster)
    dest = (ev.destination_namespace or scan.namespace, ev.destination_service, ev.port, ev.protocol)
    return Verification("agent", e1, e2, e3, e4, destination=dest,
                        site_ids=[site.site_id] if site else [],
                        static_dead=bool(site and site.reachability.status == FAIL),
                        question_id=q.question_id)
