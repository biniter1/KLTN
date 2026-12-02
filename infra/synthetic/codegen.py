"""
Sinh source code thật + file lịch harness cho các service cấy (DOT_DU_LIEU_MOI.md mục 2).

Đầu ra (dưới `--out`):
    src/<trial>/<service>/main.py            code chạy thật (được đóng vào image)
    src/<trial>/<service>/legacy/<x>.py      code cũ KHÔNG được import (mồi nhử A6/A7)
    src/<trial>/<service>/README.md
    src/<trial>/<service>/.github/pull_requests.json
    plans/<trial>/<service>.json             lịch harness (ngoài source, Tầng 2 không đọc)

Thư mục `src/` vừa là code chạy trong pod vừa là thư mục Tầng 2 đọc -> code, config, lưu
lượng nhất quán. 3 kiểu viết (functional / client_class / settings) để Tầng 2 không học
được 1 khuôn duy nhất.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Optional

from synth_pool import NAMESPACE, SynthEdge, SynthService, SynthTrial, Archetype, Label

_GRPC = {
    "cartservice": ("CartServiceStub", "GetCart", 'demo_pb2.GetCartRequest(user_id="{who}")'),
    "productcatalogservice": ("ProductCatalogServiceStub", "ListProducts", "demo_pb2.Empty()"),
    "currencyservice": ("CurrencyServiceStub", "GetSupportedCurrencies", "demo_pb2.Empty()"),
    "paymentservice": ("PaymentServiceStub", "Charge",
                       'demo_pb2.ChargeRequest(amount=demo_pb2.Money(currency_code="USD", units=1), '
                       'credit_card=TEST_CARD)'),
    "shippingservice": ("ShippingServiceStub", "GetQuote",
                        'demo_pb2.GetQuoteRequest(address=HQ_ADDRESS, '
                        'items=[demo_pb2.CartItem(product_id="OLJCESPC7Z", quantity=1)])'),
    "emailservice": ("EmailServiceStub", "SendOrderConfirmation",
                     'demo_pb2.SendOrderConfirmationRequest(email="ops@example.com", '
                     'order=demo_pb2.OrderResult(order_id="{who}"))'),
    "recommendationservice": ("RecommendationServiceStub", "ListRecommendations",
                              'demo_pb2.ListRecommendationsRequest(user_id="{who}", product_ids=["OLJCESPC7Z"])'),
    "adservice": ("AdServiceStub", "GetAds", 'demo_pb2.AdRequest(context_keys=["kitchen"])'),
}
_GRPC_HELPERS = '''TEST_CARD = demo_pb2.CreditCardInfo(credit_card_number="4432-8015-6152-0454", credit_card_cvv=672,
                                   credit_card_expiration_year=2039, credit_card_expiration_month=1)
HQ_ADDRESS = demo_pb2.Address(street_address="1600 Amphitheatre Parkway", city="Mountain View",
                              state="CA", country="United States", zip_code=94043)
'''
_VERBS = ("sync", "refresh", "pull", "push", "check", "load", "export", "reconcile", "fetch", "publish")
_NOUNS = ("orders", "inventory", "quotes", "ledger", "catalog", "rates", "events", "profiles", "batches", "items")


# ---------------------------------------------------------------- địa chỉ
def address_value(edge: SynthEdge, rng: Optional[random.Random] = None) -> str:
    """Giá trị địa chỉ đích (dùng cho env của Deployment hoặc hằng số trong code). Biến thể
    tên host (ngắn / svc.ns / FQDN) để Config Collector và Tầng 2 gặp đủ dạng."""
    host = edge.destination
    if rng is not None:
        host = rng.choice([host, f"{host}.{NAMESPACE}", f"{host}.{NAMESPACE}.svc.cluster.local"])
    if edge.protocol == "HTTP":
        return f"http://{host}:{edge.port}"
    if edge.protocol == "GRPC":
        return f"{host}:{edge.port}"
    if edge.destination.startswith("redis"):
        return f"redis://{host}:{edge.port}/0"
    return f"postgresql://app@{host}:{edge.port}/app"


def _http_path(edge: SynthEdge) -> str:
    """frontend của OB chỉ trả 200 cho path có thật; service cấy trả 200 mọi /api/*."""
    if edge.path:
        return edge.path
    if edge.destination == "frontend":
        return "/product/OLJCESPC7Z"
    return f"/api/v1/{random.Random(edge.edge_id + edge.source).choice(_NOUNS)}"


def call_spec(edge: SynthEdge) -> dict:
    """Spec cho client chung của harness (chỉ dùng cho lưu lượng lạc A7)."""
    addr = address_value(edge)
    if edge.protocol == "HTTP":
        return {"protocol": "HTTP", "url": f"{addr}{_http_path(edge)}"}
    if edge.protocol == "GRPC":
        return {"protocol": "GRPC", "service": edge.destination, "addr": addr}
    if edge.destination.startswith("redis"):
        return {"protocol": "TCP", "kind": "redis", "url": addr}
    return {"protocol": "TCP", "kind": "postgres", "dsn": addr}


# ---------------------------------------------------------------- thân lời gọi
def _call_body(edge: SynthEdge, target: str, who: str, indent: str) -> list[str]:
    """Các dòng code gọi đích; `target` là biểu thức Python cho địa chỉ."""
    if edge.protocol == "HTTP":
        path = _http_path(edge)
        return [f'resp = requests.get(f"{{{target}}}{path}", timeout=5)', "resp.raise_for_status()"]
    if edge.protocol == "GRPC":
        stub, method, req = _GRPC[edge.destination]
        return [f"with grpc.insecure_channel({target}) as channel:",
                f"    demo_pb2_grpc.{stub}(channel).{method}({req.format(who=who)}, timeout=5)"]
    if edge.destination.startswith("redis"):
        return [f"client = redis.Redis.from_url({target}, socket_timeout=5)", "try:",
                f'    client.incr("{who}:runs")', "finally:", "    client.close()"]
    return [f"with psycopg.connect({target}, connect_timeout=5) as conn:",
            '    conn.execute("SELECT count(*) FROM pg_stat_activity")']


def _imports(edges: list[SynthEdge]) -> list[str]:
    lines = ["import os"]
    protos = {e.protocol for e in edges}
    if "HTTP" in protos:
        lines.append("import requests")
    if "GRPC" in protos:
        lines += ["import grpc", "import demo_pb2", "import demo_pb2_grpc"]
    if any(e.destination.startswith("redis") for e in edges):
        lines.append("import redis")
    if any(e.destination.startswith("postgres") for e in edges):
        lines.append("import psycopg")
    return lines


def _fn_name(edge: SynthEdge, rng: random.Random) -> str:
    return f"{rng.choice(_VERBS)}_{rng.choice(_NOUNS)}"


def _const_name(edge: SynthEdge) -> str:
    return re.sub(r"[^A-Z0-9]", "_", edge.destination.upper()) + "_TARGET"


# ---------------------------------------------------------------- 3 kiểu viết main.py
def render_main(svc: SynthService, rng: random.Random) -> str:
    live = [e for e in svc.edges if e.code_location in ("main", "rare")]
    if svc.role != "app":
        return _render_probe(svc)
    header = [f'"""{svc.name} — background worker."""', ""] + _imports(live) + [
        "", "from synth_runtime import job, serve", ""]
    if any(e.protocol == "GRPC" for e in live):
        header += [_GRPC_HELPERS]
    names = {e.edge_id: _fn_name(e, rng) for e in live}
    if len(set(names.values())) < len(names):  # tránh trùng tên hàm
        names = {k: f"{v}_{i}" for i, (k, v) in enumerate(names.items())}
    style = svc.template
    if not live:  # mọi lời gọi đã chuyển vào legacy/ -> chỉ còn phục vụ HTTP
        body = ["", "# All outbound integrations were retired."]
    elif style == "functional":
        body = _style_functional(live, names, svc.name)
    elif style == "client_class":
        body = _style_client_class(live, names, svc.name)
    else:
        body = _style_settings(live, names, svc.name)
    return "\n".join(header + body + ["", 'if __name__ == "__main__":', "    serve()", ""])


def _addr_expr_constant(e: SynthEdge, rng: random.Random) -> str:
    return f'os.environ["{e.env_var}"]' if e.env_var else repr(address_value(e, rng))


def _decorator(e: SynthEdge) -> str:
    return f'@job("{e.edge_id}", schedule="quarterly")' if e.code_location == "rare" else f'@job("{e.edge_id}")'


def _rare_doc(e: SynthEdge) -> list[str]:
    return ['    """Quarter-end close; runs on the last day of each quarter."""'] if e.code_location == "rare" else []


def _style_functional(edges, names, who) -> list[str]:
    rng = random.Random(who)
    out = []
    for e in edges:
        out.append(f"{_const_name(e)} = {_addr_expr_constant(e, rng)}")
    out.append("")
    for e in edges:
        out += ["", _decorator(e), f"def {names[e.edge_id]}():"] + _rare_doc(e)
        out += ["    " + line for line in _call_body(e, _const_name(e), who, "    ")]
    return out


def _style_client_class(edges, names, who) -> list[str]:
    rng = random.Random(who + "c")
    out = ["", "class Upstreams:", '    """Outbound calls made by this worker."""', "",
           "    def __init__(self):"]
    for e in edges:
        out.append(f"        self.{_const_name(e).lower()} = {_addr_expr_constant(e, rng)}")
    for e in edges:
        out += ["", f"    def {names[e.edge_id]}(self):"]
        out += ["        " + line for line in _call_body(e, f"self.{_const_name(e).lower()}", who, "        ")]
    out += ["", "", "UPSTREAMS = Upstreams()", ""]
    for e in edges:
        out += ["", _decorator(e), f"def run_{names[e.edge_id]}():"] + _rare_doc(e)
        out.append(f"    UPSTREAMS.{names[e.edge_id]}()")
    return out


def _style_settings(edges, names, who) -> list[str]:
    rng = random.Random(who + "s")
    out = ["", "SETTINGS = {"]
    for e in edges:
        key = _const_name(e).lower()
        val = f'os.environ.get("{e.env_var}")' if e.env_var else repr(address_value(e, rng))
        out.append(f'    "{key}": {val},')
    out += ["}", ""]
    for e in edges:
        out += ["", _decorator(e), f"def {names[e.edge_id]}():"] + _rare_doc(e)
        out += ["    " + line for line in _call_body(e, f'SETTINGS["{_const_name(e).lower()}"]', who, "    ")]
    return out


def _render_probe(svc: SynthService) -> str:
    e = svc.edges[0]
    kind = "Uptime checker" if svc.role == "healthcheck" else "Metrics collector"
    return "\n".join([
        f'"""{svc.name} — {kind.lower()}."""', "", "import requests", "", "from synth_runtime import job, serve", "",
        f'TARGET = "{address_value(e)}{e.path}"', "", "", f'@job("{e.edge_id}")', "def probe():",
        "    requests.get(TARGET, timeout=5).raise_for_status()", "", "",
        'if __name__ == "__main__":', "    serve()", ""])


def render_legacy(svc: SynthService, rng: random.Random) -> dict[str, str]:
    """File legacy/ (không được import): dùng ĐÚNG kiểu client như code thật để mồi nhử giống
    cạnh dương — chỉ khác ở chỗ không có đường chạy tới."""
    files = {}
    for e in svc.edges:
        if e.code_location != "legacy":
            continue
        target = f'os.environ["{e.env_var}"]' if e.env_var else repr(address_value(e, rng))
        lines = [f'"""Old {e.destination} integration. Deprecated — no longer imported."""', ""]
        lines += _imports([e]) + [""]
        if e.protocol == "GRPC":
            lines += [_GRPC_HELPERS]
        lines += [f"TARGET = {target}", "", "", f"def legacy_{_fn_name(e, rng)}():"]
        lines += ["    " + line for line in _call_body(e, "TARGET", svc.name, "    ")]
        files[f"legacy/old_{e.destination.replace('-', '_')}.py"] = "\n".join(lines) + "\n"
    return files


def render_readme(svc: SynthService, rng: random.Random) -> str:
    lines = [f"# {svc.name}", "", "Background worker. Jobs are registered with `@job` and scheduled externally.", ""]
    deps = [e for e in svc.edges if e.readme_mention and e.label == Label.DEP]
    stale = [e for e in svc.edges if e.readme_mention and e.label == Label.NONE]
    if deps:
        lines += ["## Upstreams", ""] + [f"- `{e.destination}` ({e.protocol})" for e in deps] + [""]
    if stale:
        lines += ["## History", ""] + [
            f"- Previously used `{e.destination}`; the integration was moved to `legacy/` and is no longer called."
            for e in stale] + [""]
    if svc.role != "app":
        lines += ["Probe worker."]
    return "\n".join(lines) + "\n"


def render_prs(svc: SynthService, rng: random.Random, start_number: int) -> list[dict]:
    prs, n = [], start_number
    for e in svc.edges:
        if not e.pr_mention or svc.role != "app":
            continue
        n += 1
        if e.label == Label.DEP:
            title = f"Add {e.destination} client to {svc.name}"
            body = f"Introduces a call from `{svc.name}` to `{e.destination}` ({e.protocol})."
        else:
            title = f"Remove {e.destination} integration"
            body = f"`{svc.name}` no longer calls `{e.destination}`; old client kept under `legacy/` for reference."
        prs.append({"number": n, "title": title, "body": body, "state": "merged"})
    return prs


def render_plan(svc: SynthService) -> dict:
    jobs, bursts = {}, []
    for e in svc.edges:
        if e.burst_count:
            bursts.append({"date": e.active_dates[0], "hour": 10, "count": e.burst_count, "call": call_spec(e)})
        elif e.active_dates and e.code_location != "rare":
            jobs[e.edge_id] = {"dates": e.active_dates, "rpm": e.rpm, "minutes": e.minutes_per_day,
                               "start_minute": 0 if e.minutes_per_day >= 1440 else 120}
    return {"jobs": jobs, "bursts": bursts}


def generate(trials: list[SynthTrial], out_dir) -> None:
    out = Path(out_dir)
    pr_number = 100
    for t in trials:
        for svc in t.services:
            rng = random.Random(f"{t.trial_id}/{svc.name}")
            root = out / "src" / t.trial_id / svc.name
            root.mkdir(parents=True, exist_ok=True)
            (root / "main.py").write_text(render_main(svc, rng), encoding="utf-8")
            for rel, text in render_legacy(svc, rng).items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
            (root / "README.md").write_text(render_readme(svc, rng), encoding="utf-8")
            prs = render_prs(svc, rng, pr_number)
            pr_number += len(prs)
            (root / ".github").mkdir(exist_ok=True)
            (root / ".github" / "pull_requests.json").write_text(json.dumps(prs, indent=2), encoding="utf-8")
            plan_path = out / "plans" / t.trial_id / f"{svc.name}.json"
            plan_path.parent.mkdir(parents=True, exist_ok=True)
            plan_path.write_text(json.dumps(render_plan(svc), indent=2), encoding="utf-8")


def main(argv=None) -> int:
    """Sinh trọn bộ: ground truth + manifest.json (synth_pool) + src/ + plans/ (codegen)."""
    import argparse
    from datetime import date

    from synth_pool import generate_trials, write_outputs

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--window-start", required=True, help="ngày đầu cửa sổ 7 ngày (UTC), vd 2026-12-08")
    p.add_argument("--n-trials", type=int, default=15)
    p.add_argument("--out", required=True)
    args = p.parse_args(argv)
    trials = generate_trials(args.n_trials, window_start=date.fromisoformat(args.window_start))
    write_outputs(trials, args.out)
    generate(trials, args.out)
    print(f"{len(trials)} trial, {sum(len(t.edges) for t in trials)} cạnh, "
          f"{sum(len(t.services) for t in trials)} service -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
