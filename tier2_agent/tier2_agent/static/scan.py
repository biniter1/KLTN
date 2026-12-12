"""Chạy lớp quét tĩnh [S] cho từng service (TIER2_AGENT_V2.md mục 3).

Kết quả 1 service: danh sách điểm gọi (kèm phân giải đích và khả năng chạy), cạnh
C_static (gộp các điểm gọi RESOLVED, không tính file test) và thông tin độ phủ để
lưới an toàn (mục 7) đánh dấu service mù.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from .call_graph import CallGraph, build_call_graph, entry_files_from_commands
from .call_sites import find_call_sites
from .k8s_targets import ClusterInfo
from .models import FAIL, OPAQUE, PASS, RESOLVED, UNKNOWN, UNRESOLVED, CallSite, StaticEdge, TraceStep
from .source_index import ServiceIndex, build_index

_RANK = {PASS: 2, UNKNOWN: 1, FAIL: 0}


@dataclass
class ServiceScan:
    service: str
    namespace: str
    root: str
    canonical: str = ""             # tên Istio thấy trong metrics (khác tên workload khi có nhãn ưu tiên)
    call_sites: list[CallSite] = field(default_factory=list)
    edges: list[StaticEdge] = field(default_factory=list)
    entry_modules: list[str] = field(default_factory=list)
    parse_errors: dict[str, str] = field(default_factory=dict)
    skipped_stubs: list[str] = field(default_factory=list)
    dynamic_markers: list[str] = field(default_factory=list)
    python_files: int = 0
    other_source_files: int = 0      # file mã nguồn ngôn ngữ khác (Go/Java/JS/C#) -> không phân tích được
    index: Optional[ServiceIndex] = field(default=None, repr=False, compare=False)
    graph: Optional[CallGraph] = field(default=None, repr=False, compare=False)
    env: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def unresolved(self) -> list[CallSite]:
        return [s for s in self.call_sites if s.status == UNRESOLVED and not s.in_test]

    @property
    def opaque(self) -> list[CallSite]:
        return [s for s in self.call_sites if s.status == OPAQUE and not s.in_test]

    def to_dict(self) -> dict:
        return {
            "service": self.service,
            "canonical": self.canonical,
            "namespace": self.namespace,
            "root": self.root,
            "entry_modules": self.entry_modules,
            "python_files": self.python_files,
            "other_source_files": self.other_source_files,
            "parse_errors": self.parse_errors,
            "skipped_stubs": self.skipped_stubs,
            "dynamic_markers": self.dynamic_markers,
            "call_sites": [s.to_dict() for s in self.call_sites],
            "edges": [e.to_dict() for e in self.edges],
        }


OTHER_SOURCE_SUFFIXES = {".go", ".java", ".js", ".ts", ".cs", ".rb", ".php", ".rs", ".kt", ".scala"}


def _count_other_sources(root: Path) -> int:
    return sum(1 for p in root.rglob("*") if p.suffix in OTHER_SOURCE_SUFFIXES and "node_modules" not in p.parts)


def aggregate_edges(sites: Iterable[CallSite], namespace: str, source: Optional[str] = None) -> list[StaticEdge]:
    edges: dict[tuple, StaticEdge] = {}
    for s in sites:
        if s.status != RESOLVED or s.in_test or s.target is None:
            continue
        t = s.target
        e = StaticEdge(source=source or s.service, source_namespace=namespace, destination=t.service,
                       destination_namespace=t.namespace, port=t.port, protocol=t.protocol,
                       in_cluster=t.in_cluster)
        if e.key not in edges:
            e.reachability = s.reachability.status
            edges[e.key] = e
        cur = edges[e.key]
        cur.site_ids.append(s.site_id)
        cur.reachability = max(cur.reachability, s.reachability.status, key=lambda x: _RANK[x])
    return sorted(edges.values(), key=lambda e: tuple("" if x is None else str(x) for x in e.key))


def scan_service(service: str, root: str | Path, cluster: Optional[ClusterInfo], namespace: str,
                 entry_paths: Optional[list[str]] = None) -> ServiceScan:
    root = Path(root)
    index = build_index(service, root)
    workload = cluster.workload_for(service, namespace) if cluster else None
    env = dict(workload.env) if workload else {}
    if entry_paths is None:
        entry_paths = entry_files_from_commands(workload.commands) if workload else []
    graph: CallGraph = build_call_graph(index, entry_paths)
    sites = find_call_sites(index, env, cluster, namespace)
    for s in sites:
        mod = index.by_path[s.file].name
        r = graph.reachability(mod, s.function)
        r.chain = list(r.chain) + [TraceStep(file=s.file, line=s.line, quote=s.quote, symbol=s.function,
                                             note="điểm gọi")]
        s.reachability = r
    scan = ServiceScan(service=service, namespace=namespace, root=str(root),
                       canonical=workload.canonical if workload else service, call_sites=sites,
                       entry_modules=graph.entry_modules,
                       parse_errors={m.path: m.parse_error for m in index.modules.values() if m.parse_error},
                       skipped_stubs=index.skipped_stubs, dynamic_markers=graph.dynamic,
                       python_files=len(index.modules), other_source_files=_count_other_sources(root),
                       index=index, graph=graph, env=env)
    scan.edges = aggregate_edges(sites, namespace, scan.canonical)
    return scan


def discover_services(src_root: str | Path, layout: str = "flat") -> dict[str, Path]:
    """Tìm thư mục source của từng service.

    layout="flat":  <src_root>/<service>/...
    layout="trial": <src_root>/<trial>/<service>/...   (bộ D1)
    """
    src_root = Path(src_root)
    out: dict[str, Path] = {}
    groups = [src_root] if layout == "flat" else sorted(p for p in src_root.iterdir() if p.is_dir())
    for g in groups:
        for svc in sorted(p for p in g.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if svc.name in out:
                raise ValueError(f"trùng tên service `{svc.name}` ({out[svc.name]} và {svc})")
            out[svc.name] = svc
    return out


def scan_all(services: dict[str, Path], cluster: Optional[ClusterInfo], namespace: str) -> list[ServiceScan]:
    return [scan_service(name, root, cluster, namespace) for name, root in sorted(services.items())]
