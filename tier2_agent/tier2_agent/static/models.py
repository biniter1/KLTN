"""Kiểu dữ liệu của lớp quét tĩnh [S] (TIER2_AGENT_V2.md mục 3).

Không phụ thuộc LLM. Mọi kết quả đều tất định với cùng source + manifest.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

# Trạng thái phân giải đích của 1 điểm gọi (mục 3.2)
RESOLVED = "RESOLVED"
UNRESOLVED = "UNRESOLVED"
OPAQUE = "OPAQUE"

# Kết quả kiểm chạy được (dùng chung với E3, mục 5)
PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

# Nhóm API mạng (mục 3.1)
KIND_HTTP = "HTTP"
KIND_GRPC = "GRPC"
KIND_REDIS = "REDIS"
KIND_POSTGRES = "POSTGRES"
KIND_SOCKET = "SOCKET"

# Giao thức theo cách ground truth / Tầng 1 ghi
PROTOCOL_OF_KIND = {
    KIND_HTTP: "HTTP",
    KIND_GRPC: "GRPC",
    KIND_REDIS: "TCP",
    KIND_POSTGRES: "TCP",
    KIND_SOCKET: "TCP",
}


@dataclass(frozen=True)
class TraceStep:
    """1 bước trong đường đi của địa chỉ hoặc chuỗi gọi.

    Bước trong code có `file`/`line`/`quote`; bước tra config có `config`
    (vd `env:PAY_URL`) và `value`. Giá trị lấy từ Secret không bao giờ được ghi.
    """

    file: Optional[str] = None
    line: Optional[int] = None
    quote: Optional[str] = None
    symbol: Optional[str] = None
    config: Optional[str] = None
    value: Optional[str] = None
    note: Optional[str] = None

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass(frozen=True)
class Target:
    """Đích đã phân giải của 1 điểm gọi."""

    host: str                      # host thô sau khi bỏ scheme/user/path
    service: str                   # tên Service (host đã bỏ .ns / .svc.cluster.local)
    namespace: Optional[str]       # None nếu host là tên ngoài cụm
    port: Optional[int]
    protocol: str                  # HTTP / GRPC / TCP
    in_cluster: Optional[bool] = None   # True/False nếu tra được danh mục Service, None nếu không có danh mục
    port_known: Optional[bool] = None   # cổng có trong Service không (None nếu không tra được)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Reachability:
    """Điểm gọi có chạy được từ 1 điểm vào không (mục 3.3)."""

    status: str = UNKNOWN          # PASS / FAIL / UNKNOWN
    reason: str = ""
    chain: list[TraceStep] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"status": self.status, "reason": self.reason, "chain": [s.to_dict() for s in self.chain]}


@dataclass
class CallSite:
    """1 lời gọi AST tới API mạng đã biết."""

    service: str
    file: str                      # đường dẫn tương đối trong source của service
    line: int
    end_line: int
    function: str                  # qualname hàm bao ngoài, "<module>" nếu ở cấp module
    kind: str                      # HTTP / GRPC / REDIS / POSTGRES / SOCKET
    api: str                       # vd "requests.get", "grpc.insecure_channel"
    quote: str                     # dòng code (đã strip)
    address_expr: str              # mã nguồn biểu thức địa chỉ, "" nếu không có
    status: str = UNRESOLVED       # RESOLVED / UNRESOLVED / OPAQUE
    target: Optional[Target] = None
    address_trace: list[TraceStep] = field(default_factory=list)
    reason: str = ""               # vì sao UNRESOLVED / OPAQUE
    in_test: bool = False
    reachability: Reachability = field(default_factory=Reachability)

    @property
    def site_id(self) -> str:
        return f"{self.service}:{self.file}:{self.line}"

    @property
    def protocol(self) -> str:
        return PROTOCOL_OF_KIND[self.kind]

    def to_dict(self) -> dict:
        return {
            "site_id": self.site_id,
            "service": self.service,
            "file": self.file,
            "line": self.line,
            "end_line": self.end_line,
            "function": self.function,
            "kind": self.kind,
            "protocol": self.protocol,
            "api": self.api,
            "quote": self.quote,
            "address_expr": self.address_expr,
            "status": self.status,
            "target": self.target.to_dict() if self.target else None,
            "address_trace": [s.to_dict() for s in self.address_trace],
            "reason": self.reason,
            "in_test": self.in_test,
            "reachability": self.reachability.to_dict(),
        }


@dataclass
class StaticEdge:
    """Cạnh ứng viên C_static: gộp các điểm gọi RESOLVED cùng (nguồn, đích, cổng, giao thức)."""

    source: str
    source_namespace: str
    destination: str
    destination_namespace: Optional[str]
    port: Optional[int]
    protocol: str
    site_ids: list[str] = field(default_factory=list)
    reachability: str = UNKNOWN    # tốt nhất trong các điểm gọi: PASS > UNKNOWN > FAIL
    in_cluster: Optional[bool] = None

    @property
    def key(self) -> tuple:
        return (self.source_namespace, self.source, self.destination_namespace, self.destination,
                self.port, self.protocol)

    def to_dict(self) -> dict:
        return asdict(self)
