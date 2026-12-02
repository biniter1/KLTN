"""
Bộ sinh kịch bản đợt dữ liệu mới (docs/design/DOT_DU_LIEU_MOI.md mục 2–3).

Thay `scenarios/scenario_pool.py` (cạnh cấy = harness pod mang danh service Online Boutique).
Ở đây mỗi trial có 4 SERVICE CẤY RIÊNG, tên riêng, có source code thật; chính code đó sinh
lưu lượng. Thành phần CỐ ĐỊNH mỗi trial (mẫu số bằng nhau giữa trial):

    A1 STRONG · A2 STRONG_TCP · A3 SPARSE ×2 · A4 DORMANT_CONFIG · A5 DORMANT_CODE
    A6 STALE · A7 SPURIOUS · N1 NOISE_HEALTH · N2 NOISE_MONITOR

Ground truth 3 nhãn: DEP (có lời gọi chạy tới được trong source) · ALLOW_NONDEP
(healthcheck/monitoring — cần cho phép, không phải phụ thuộc) · NONE.

Mọi thứ nằm trong 1 namespace dùng chung (giống mô hình shared-eval cũ) để giữ nguyên
collector + `trial_scope.owner_map`; trial phân biệt bằng service NGUỒN (tên riêng mỗi trial).
Tất định theo seed.
"""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from enum import Enum
from typing import Optional

NAMESPACE = "shared-eval"
SYNTH_PORT = 8080

# Đích Online Boutique: tên Service -> (port, giao thức). frontend là HTTP duy nhất.
OB_TARGETS: dict[str, tuple[int, str]] = {
    "frontend": (80, "HTTP"),
    "cartservice": (7070, "GRPC"),
    "productcatalogservice": (3550, "GRPC"),
    "currencyservice": (7000, "GRPC"),
    "paymentservice": (50051, "GRPC"),
    "shippingservice": (50051, "GRPC"),
    "emailservice": (5000, "GRPC"),
    "recommendationservice": (8080, "GRPC"),
    "adservice": (9555, "GRPC"),
}
# Kho dữ liệu dùng chung (TCP) — deploy cùng namespace.
DATASTORES: dict[str, tuple[int, str]] = {"redis-store": (6379, "TCP"), "postgres-store": (5432, "TCP")}

# Tên trung tính (không gợi nghiệp vụ -> không đoán đích qua tên). 15 trial × 6 = 90 tên.
_ANIMALS = ("otter", "lynx", "heron", "badger", "marten", "ibis", "gecko", "tapir", "okapi", "quokka",
            "civet", "dingo", "egret", "ferret", "gibbon", "hyrax", "jackal", "kiwi", "lemur", "magpie",
            "narwhal", "ocelot", "puffin", "raven", "serval", "tamarin", "urial", "vole", "walrus", "yak")
_SUFFIXES = ("api", "worker", "svc", "agent", "core", "hub")

TEMPLATES = ("functional", "client_class", "settings")


class Archetype(str, Enum):
    STRONG = "A1_STRONG"
    STRONG_TCP = "A2_STRONG_TCP"
    SPARSE = "A3_SPARSE"
    DORMANT_CONFIG = "A4_DORMANT_CONFIG"
    DORMANT_CODE = "A5_DORMANT_CODE"
    STALE = "A6_STALE"
    SPURIOUS = "A7_SPURIOUS"
    NOISE_HEALTH = "N1_NOISE_HEALTH"
    NOISE_MONITOR = "N2_NOISE_MONITOR"


class Label(str, Enum):
    DEP = "DEP"
    ALLOW_NONDEP = "ALLOW_NONDEP"
    NONE = "NONE"


# archetype -> (nhãn, có env config?, code ở đâu, lưu lượng)
#   code: "main" = lời gọi chạy thật trong main.py · "rare" = trong main.py nhưng nhánh hiếm
#         (không chạy trong cửa sổ) · "legacy" = file legacy/ không được import · None
#   traffic: "full" 7/7 · "sparse" 1–2 ngày · "none" · "burst" vài request 1 ngày · "noise"
ARCHETYPE_SPEC: dict[Archetype, tuple[Label, bool, Optional[str], str]] = {
    Archetype.STRONG: (Label.DEP, True, "main", "full"),
    Archetype.STRONG_TCP: (Label.DEP, True, "main", "full"),
    Archetype.SPARSE: (Label.DEP, False, "main", "sparse"),
    Archetype.DORMANT_CONFIG: (Label.DEP, True, "rare", "none"),
    Archetype.DORMANT_CODE: (Label.DEP, False, "rare", "none"),
    Archetype.STALE: (Label.NONE, True, "legacy", "none"),
    Archetype.SPURIOUS: (Label.NONE, False, "legacy", "burst"),
    Archetype.NOISE_HEALTH: (Label.ALLOW_NONDEP, False, None, "noise"),
    Archetype.NOISE_MONITOR: (Label.ALLOW_NONDEP, False, None, "noise"),
}

# Thành phần cố định 8 cạnh cấy / trial, chia cho 4 service nguồn (mỗi service 2 cạnh).
TRIAL_COMPOSITION = (
    Archetype.STRONG, Archetype.STRONG_TCP, Archetype.SPARSE, Archetype.SPARSE,
    Archetype.DORMANT_CONFIG, Archetype.DORMANT_CODE, Archetype.STALE, Archetype.SPURIOUS,
)


@dataclass
class SynthEdge:
    edge_id: str                     # mã mờ c1..c8 — khóa lịch chạy, không chứa tên đích
    archetype: Archetype
    label: Label
    source: str
    destination: str
    port: int
    protocol: str                    # HTTP | GRPC | TCP
    destination_kind: str            # ob | synth | datastore
    in_config: bool                  # có biến env trong Deployment trỏ tới đích
    env_var: Optional[str]           # tên biến env (khi in_config hoặc code đọc env)
    code_location: Optional[str]     # main | rare | legacy | None
    readme_mention: bool
    pr_mention: bool
    active_dates: list[str] = field(default_factory=list)   # ngày UTC có lưu lượng
    rpm: int = 0                     # request/phút trong khung chạy
    minutes_per_day: int = 0         # số phút chạy mỗi ngày active
    burst_count: int = 0             # SPURIOUS: tổng số request trong ngày duy nhất
    path: Optional[str] = None       # HTTP path (noise: /healthz, /metrics)

    def pair_key(self, namespace: str = NAMESPACE) -> str:
        return f"{namespace}|{self.source}|{namespace}|{self.destination}"

    def expected_requests(self) -> int:
        if self.burst_count:
            return self.burst_count
        return len(self.active_dates) * self.rpm * self.minutes_per_day


@dataclass
class SynthService:
    name: str
    template: str
    role: str = "app"                # app | healthcheck | scraper
    edges: list[SynthEdge] = field(default_factory=list)


@dataclass
class SynthTrial:
    trial_id: str
    seed: int
    services: list[SynthService] = field(default_factory=list)

    @property
    def edges(self) -> list[SynthEdge]:
        return [e for s in self.services for e in s.edges]

    def ground_truth(self, namespace: str = NAMESPACE) -> list[dict]:
        out = []
        for e in self.edges:
            row = asdict(e)
            row.update(trial_id=self.trial_id, archetype=e.archetype.value, label=e.label.value,
                       pair_key=e.pair_key(namespace), expected_requests=e.expected_requests())
            out.append(row)
        return out


def window_dates(window_start: date, window_days: int = 7) -> list[str]:
    return [(window_start + timedelta(days=i)).isoformat() for i in range(window_days)]


def _env_var_name(rng: random.Random, destination: str, k: int) -> str:
    base = destination.upper().replace("-", "_")
    style = rng.randrange(4)
    if style == 0:
        return f"{base}_ADDR"
    if style == 1:
        return f"{base}_URL"
    if style == 2:
        return f"{base}_ENDPOINT"
    return f"UPSTREAM_{k}_URL"            # tên mờ, không chứa tên đích


def generate_trials(n_trials: int = 15, *, window_start: date, window_days: int = 7,
                    base_seed: int = 20261202) -> list[SynthTrial]:
    rng_names = random.Random(base_seed)
    names = [f"{a}-{s}" for a in _ANIMALS for s in _SUFFIXES]
    rng_names.shuffle(names)
    need = n_trials * 6
    if len(names) < need:
        raise ValueError("không đủ tên service")
    trials = []
    for t in range(n_trials):
        trial_id = f"trial-{t + 1:02d}"
        trial_names = names[t * 6:(t + 1) * 6]
        trials.append(_generate_trial(trial_id, base_seed + t + 1, trial_names, window_start, window_days))
    return trials


def _generate_trial(trial_id: str, seed: int, names: list[str], window_start: date,
                    window_days: int) -> SynthTrial:
    rng = random.Random(seed)
    dates = window_dates(window_start, window_days)
    app_names, health_name, scraper_name = names[:4], names[4], names[5]
    services = [SynthService(n, rng.choice(TEMPLATES)) for n in app_names]

    archetypes = list(TRIAL_COMPOSITION)
    rng.shuffle(archetypes)
    used_pairs: set[tuple[str, str]] = set()
    env_counter = 0
    for i, arch in enumerate(archetypes):
        src = services[i // 2]
        label, in_config, code_loc, traffic = ARCHETYPE_SPEC[arch]
        dest, (port, proto), kind = _pick_destination(rng, arch, src.name, app_names, used_pairs)
        used_pairs.add((src.name, dest))
        env_counter += 1
        reads_env = in_config  # có config thì code đọc qua env; không thì hardcode địa chỉ
        edge = SynthEdge(
            edge_id=f"c{i + 1}", archetype=arch, label=label, source=src.name, destination=dest,
            port=port, protocol=proto, destination_kind=kind, in_config=in_config,
            env_var=_env_var_name(rng, dest, env_counter) if reads_env else None,
            code_location=code_loc,
            # một nửa cạnh DEP có README nhắc đích; một nửa mồi nhử STALE có ghi chú "đã bỏ"
            # (README không được trở thành nhãn)
            readme_mention=rng.random() < 0.5 if arch != Archetype.SPURIOUS else False,
            pr_mention=rng.random() < 0.5,
        )
        _apply_traffic(rng, edge, traffic, dates)
        src.edges.append(edge)

    # Nhiễu: healthcheck và scraper gọi /healthz, /metrics của 2 service cấy trong trial.
    health = SynthService(health_name, "functional", role="healthcheck")
    scraper = SynthService(scraper_name, "functional", role="scraper")
    for svc, arch, path in ((health, Archetype.NOISE_HEALTH, "/healthz"),
                            (scraper, Archetype.NOISE_MONITOR, "/metrics")):
        dest = rng.choice(app_names)
        svc.edges.append(SynthEdge(
            edge_id="n1" if arch == Archetype.NOISE_HEALTH else "n2", archetype=arch,
            label=Label.ALLOW_NONDEP, source=svc.name, destination=dest, port=SYNTH_PORT, protocol="HTTP",
            destination_kind="synth", in_config=False, env_var=None, code_location=None,
            readme_mention=False, pr_mention=False, active_dates=list(dates), rpm=6, minutes_per_day=1440,
            path=path,
        ))
    services += [health, scraper]
    return SynthTrial(trial_id, seed, services)


def _pick_destination(rng, arch, source, app_names, used_pairs):
    if arch == Archetype.STRONG_TCP:
        options = [(d, DATASTORES[d], "datastore") for d in DATASTORES]
    else:
        options = [(d, OB_TARGETS[d], "ob") for d in OB_TARGETS]
        options += [(d, (SYNTH_PORT, "HTTP"), "synth") for d in app_names if d != source]
    options = [o for o in options if (source, o[0]) not in used_pairs]
    return rng.choice(options)


def _apply_traffic(rng, edge: SynthEdge, traffic: str, dates: list[str]) -> None:
    if traffic == "full":
        edge.active_dates = list(dates)
        edge.rpm = rng.randint(20, 60) if edge.protocol != "TCP" else rng.randint(6, 20)
        edge.minutes_per_day = 1440
    elif traffic == "sparse":
        k = rng.randint(1, 2)
        edge.active_dates = sorted(rng.sample(dates, k))
        edge.rpm = rng.randint(1, 3)
        edge.minutes_per_day = rng.randint(30, 80)          # ≤ 2×3×80 = 480 request
    elif traffic == "burst":
        edge.active_dates = [rng.choice(dates)]
        edge.burst_count = rng.randint(3, 10)


def write_outputs(trials: list[SynthTrial], out_dir) -> None:
    """ground_truth/<trial>.json (danh sách cạnh) + manifest.json (toàn bộ, cho codegen/render)."""
    from pathlib import Path

    out = Path(out_dir)
    (out / "ground_truth").mkdir(parents=True, exist_ok=True)
    for t in trials:
        (out / "ground_truth" / f"{t.trial_id}.json").write_text(
            json.dumps(t.ground_truth(), ensure_ascii=False, indent=2), encoding="utf-8")
    owner_map: dict[str, list[str]] = {}
    for t in trials:
        for e in t.edges:
            owner_map.setdefault(e.pair_key(), []).append(t.trial_id)
    (out / "owner_map.json").write_text(json.dumps(owner_map, indent=2), encoding="utf-8")
    (out / "manifest.json").write_text(json.dumps(
        [{"trial_id": t.trial_id, "seed": t.seed,
          "services": [{"name": s.name, "template": s.template, "role": s.role,
                        "edges": [e["edge_id"] for e in t.ground_truth() if e["source"] == s.name]}
                       for s in t.services],
          "edges": t.ground_truth()} for t in trials], ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv=None) -> int:
    import argparse

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--window-start", required=True, help="ngày đầu cửa sổ 7 ngày (UTC), vd 2026-12-08")
    p.add_argument("--n-trials", type=int, default=15)
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    trials = generate_trials(args.n_trials, window_start=date.fromisoformat(args.window_start))
    write_outputs(trials, args.out)
    print(f"{len(trials)} trial, {sum(len(t.edges) for t in trials)} cạnh -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
