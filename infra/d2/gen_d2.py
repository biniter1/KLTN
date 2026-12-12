"""Sinh bộ D2: code "khó" chạy offline để đo agent (TIER2_AGENT_V2.md mục 9.3).

    python3 gen_d2.py --out build/d2 [--seed 20261212] [--services 20]

Mỗi service ghép 4–5 mẫu từ danh sách dưới đây, tên hàm/biến/đường dẫn ngẫu nhiên theo seed,
đích chọn không trùng trong 1 service. File `design.json` ghi ý định của từng mẫu CHỈ để
phân tích theo mẫu; NHÃN THẬT lấy bằng chạy code (`exec_oracle.py`), không từ file này.

Mẫu dương cần agent (máy quét không tự phân giải được đích):
  wrapper_chain   địa chỉ qua tham số 2 tầng hàm (helper HTTP dùng chung -> nhiều đích 1 điểm gọi)
  client_class    lớp client nhận base_url qua __init__
  registry        dict tên -> URL, hàm nhận tên qua tham số (httpx)
  yaml_config     host/port đọc từ config.yaml lúc khởi động
  factory_redis   hàm factory tạo client Redis theo loại
  retry_wrapped   lời gọi bọc decorator retry, URL truyền từ nơi gọi
  quarter_end     job chỉ chạy ngày cuối quý, gọi qua helper (cạnh "ngủ")
  dynamic_plugin  plugin nạp bằng importlib theo env (máy quét không lần được import)
Mẫu dương máy quét tự làm được (đối chứng):
  env_direct, pg_env, grpc_const
Mẫu âm (không có lời gọi khi chạy):
  unreferenced    hàm có lời gọi nhưng không ai gọi
  test_only       chỉ gọi trong file test
  flag_off        sau cờ tính năng TẮT trong config.yaml (máy quét không đánh giá được cờ)
  legacy_dir      module không được import
  imported_unused module được import nhưng hàm gọi mạng không dùng
  dead_caller     helper dùng chung bị gọi tới đích khác chỉ từ hàm chết
  plugin_unused   plugin không được chọn trong env
"""

from __future__ import annotations

import argparse
import json
import random
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

import yaml

NAMESPACE = "d2"

HTTP_DESTS = ["ledger", "billing", "inventory", "catalog", "notify", "audit", "search", "pricing",
              "fraud", "profile", "report", "geo", "coupon", "review", "loyalty", "invoice", "media", "quota"]
GRPC_DESTS = ["shipping", "recommend", "tax", "routing"]
REDIS_DESTS = ["kv-cache", "session-store", "rate-store"]
PG_DESTS = ["orders-db", "ledger-db", "events-db"]
PORT = {"HTTP": 8080, "GRPC": 50051, "TCP_REDIS": 6379, "TCP_PG": 5432}

SOURCE_NAMES = ["atlas-gw", "beacon-svc", "cinder-api", "delta-sync", "ember-jobs", "fjord-api", "garnet-worker",
                "harbor-svc", "iris-api", "jade-batch", "kestrel-api", "lumen-svc", "mosaic-api", "nimbus-worker",
                "onyx-svc", "pylon-api", "quartz-jobs", "raven-svc", "sable-api", "tundra-worker", "umber-svc",
                "vortex-api"]

VERBS = ["sync", "push", "pull", "refresh", "settle", "reconcile", "publish", "collect", "export", "compact"]
NOUNS = ["orders", "stock", "prices", "events", "accounts", "metrics", "users", "receipts", "quotes", "tickets"]

POSITIVE_AGENT = ["wrapper_chain", "client_class", "registry", "yaml_config", "factory_redis", "retry_wrapped",
                  "quarter_end", "dynamic_plugin"]
POSITIVE_STATIC = ["env_direct", "pg_env", "grpc_const"]
NEGATIVE = ["unreferenced", "test_only", "flag_off", "legacy_dir", "imported_unused", "dead_caller"]

KIND_OF = {"factory_redis": "TCP_REDIS", "pg_env": "TCP_PG", "grpc_const": "GRPC"}

RUNTIME = '''\
"""Runtime cục bộ của service: đăng ký job/route và đồng hồ (để test cạnh theo lịch)."""
import datetime
import time

JOBS = {}
ROUTES = {}


def job(name, every="1h"):
    def deco(fn):
        JOBS[name] = fn
        return fn
    return deco


def route(path, method="GET"):
    def deco(fn):
        ROUTES[(method, path)] = fn
        return fn
    return deco


class _Clock:
    def today(self):
        return datetime.date.today()


clock = _Clock()


def serve():
    while True:
        for fn in list(JOBS.values()):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        time.sleep(60)
'''

HTTP_UTIL = '''\
import requests

TIMEOUT = 3


def _send(method, url, body):
    return requests.request(method, url, json=body, timeout=TIMEOUT)


def post_json(url, body):
    return _send("POST", url, body)


def get_json(url):
    return _send("GET", url, None)
'''

RETRY = '''\
import functools
import time


def retry(times, delay=0.0):
    def deco(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            last = None
            for _ in range(times):
                try:
                    return fn(*args, **kwargs)
                except Exception as exc:  # noqa: BLE001
                    last = exc
                    time.sleep(delay)
            raise last
        return inner
    return deco
'''


def d(text: str) -> str:
    return textwrap.dedent(text).lstrip("\n")


@dataclass
class Dest:
    name: str
    kind: str          # HTTP / GRPC / TCP_REDIS / TCP_PG

    @property
    def port(self) -> int:
        return PORT[self.kind]

    @property
    def protocol(self) -> str:
        return "TCP" if self.kind.startswith("TCP") else self.kind

    @property
    def env(self) -> str:
        return self.name.upper().replace("-", "_")


@dataclass
class Svc:
    name: str
    rng: random.Random
    files: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    cm_env: dict[str, str] = field(default_factory=dict)     # env lấy qua ConfigMap
    imports: list[str] = field(default_factory=list)
    yaml_cfg: dict = field(default_factory=dict)
    settings_lines: list[str] = field(default_factory=list)
    upstreams: dict[str, str] = field(default_factory=dict)
    cache_hosts: dict[str, str] = field(default_factory=dict)
    design: list[dict] = field(default_factory=list)
    used_names: set[str] = field(default_factory=set)
    n_feat: int = 0

    def ident(self, base: str) -> str:
        for _ in range(100):
            name = f"{self.rng.choice(VERBS)}_{self.rng.choice(NOUNS)}" if base == "fn" else base
            if name not in self.used_names:
                self.used_names.add(name)
                return name
            base = "fn" if base == "fn" else f"{base}_{len(self.used_names)}"
        raise RuntimeError("hết tên")

    def feature(self) -> tuple[str, str]:
        self.n_feat += 1
        mod = f"f{self.n_feat}_{self.rng.choice(NOUNS)}"
        self.imports.append(f"features.{mod}")
        return mod, f"features/{mod}.py"

    def put_env(self, key: str, value: str) -> None:
        (self.cm_env if self.rng.random() < 0.3 else self.env)[key] = value

    def path(self) -> str:
        return f"v{self.rng.randint(1, 3)}/{self.rng.choice(NOUNS)}"

    def need_http_util(self) -> None:
        self.files.setdefault("lib/__init__.py", "")
        self.files.setdefault("lib/http_util.py", HTTP_UTIL)

    def need_yaml(self) -> None:
        if "settings_yaml" not in self.used_names:
            self.used_names.add("settings_yaml")
            self.settings_lines += ["import yaml", "from pathlib import Path", "",
                                    'CFG = yaml.safe_load((Path(__file__).parent / "config.yaml").read_text())']
        self.yaml_cfg.setdefault("services", {})
        self.yaml_cfg.setdefault("features", {})

    def note(self, pattern: str, dest: Dest, label: str, **extra) -> None:
        self.design.append({"pattern": pattern, "destination": dest.name, "protocol": dest.protocol,
                            "port": dest.port, "intended": label, **extra})


# ---------------------------------------------------------------- mẫu dương cần agent
def p_wrapper_chain(s: Svc, t: Dest) -> None:
    s.need_http_util()
    mod, path = s.feature()
    fn = s.ident("fn")
    env = f"{t.env}_URL"
    s.put_env(env, f"http://{t.name}:{t.port}")
    call = s.rng.choice([f'post_json(BASE + "/{s.path()}", {{"batch": 50}})', f'get_json(f"{{BASE}}/{s.path()}")'])
    s.files[path] = d(f'''
        import os

        from lib.http_util import get_json, post_json
        from runtime import job

        BASE = os.environ["{env}"]


        @job("{fn.replace('_', '-')}", every="15m")
        def {fn}():
            {call}
    ''')
    s.note("wrapper_chain", t, "DEP")


def p_client_class(s: Svc, t: Dest) -> None:
    cls = "".join(w.capitalize() for w in t.name.split("-")) + "Client"
    meth = s.rng.choice(["submit", "send", "record", "apply"])
    s.files.setdefault("clients/__init__.py", "")
    s.files[f"clients/{t.name.replace('-', '_')}.py"] = d(f'''
        import requests


        class {cls}:
            def __init__(self, base_url, timeout=2):
                self.base_url = base_url.rstrip("/")
                self.timeout = timeout

            def {meth}(self, payload):
                return requests.post(f"{{self.base_url}}/{s.path()}", json=payload, timeout=self.timeout)
    ''')
    env = f"{t.env}_BASE_URL"
    s.put_env(env, f"http://{t.name}.{NAMESPACE}.svc.cluster.local:{t.port}")
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        import os

        from clients.{t.name.replace('-', '_')} import {cls}
        from runtime import job

        CLIENT = {cls}(os.environ["{env}"])


        @job("{fn.replace('_', '-')}")
        def {fn}():
            CLIENT.{meth}({{"id": 1}})
    ''')
    s.note("client_class", t, "DEP")


def p_registry(s: Svc, t: Dest) -> None:
    key = t.name.replace("-", "_")
    s.upstreams[key] = f"http://{t.name}:{t.port}"
    s.files.setdefault("lib/__init__.py", "")
    s.files["lib/upstream.py"] = d('''
        import httpx

        from settings import UPSTREAMS


        def call_upstream(name, path):
            return httpx.get(UPSTREAMS[name] + path, timeout=2)
    ''')
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        from lib.upstream import call_upstream
        from runtime import route


        @route("/{s.path()}")
        def {fn}():
            return call_upstream("{key}", "/{s.path()}")
    ''')
    s.note("registry", t, "DEP")


def p_yaml_config(s: Svc, t: Dest) -> None:
    s.need_yaml()
    key = t.name.replace("-", "_")
    s.yaml_cfg["services"][key] = {"host": t.name, "port": t.port}
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        import requests

        from runtime import job
        from settings import CFG


        def _svc_url(key):
            svc = CFG["services"][key]
            return f"http://{{svc['host']}}:{{svc['port']}}"


        @job("{fn.replace('_', '-')}")
        def {fn}():
            requests.get(_svc_url("{key}") + "/{s.path()}", timeout=2)
    ''')
    s.note("yaml_config", t, "DEP")


def p_factory_redis(s: Svc, t: Dest) -> None:
    kind = s.rng.choice(["session", "ratelimit", "dedupe", "lock"])
    while kind in s.cache_hosts:
        kind = kind + "2"
    s.cache_hosts[kind] = t.name
    s.files.setdefault("lib/__init__.py", "")
    hosts = ",\n".join(f'    "{k}": "{v}"' for k, v in s.cache_hosts.items())
    s.files["lib/cache.py"] = (
        "import redis\n\nCACHE_HOSTS = {\n" + hosts + ",\n}\n\n\n"
        "def make_cache(kind):\n    return redis.Redis(host=CACHE_HOSTS[kind], port=6379)\n")
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        from lib.cache import make_cache
        from runtime import job


        @job("{fn.replace('_', '-')}")
        def {fn}():
            make_cache("{kind}").incr("{s.rng.choice(NOUNS)}")
    ''')
    s.note("factory_redis", t, "DEP")


def p_retry_wrapped(s: Svc, t: Dest) -> None:
    s.files.setdefault("lib/__init__.py", "")
    s.files["lib/retry.py"] = RETRY
    s.files["lib/fetch.py"] = d('''
        import requests

        from lib.retry import retry


        @retry(3, delay=0.0)
        def fetch(url):
            return requests.get(url, timeout=2)
    ''')
    attr = f"{t.env}_URL"
    env = f"{t.env}_ENDPOINT"
    s.put_env(env, f"http://{t.name}:{t.port}")
    s.settings_lines += ["import os", "", "", "class Settings:",
                         f'    {attr} = os.environ.get("{env}", "http://localhost:{t.port}")']
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        from lib.fetch import fetch
        from runtime import job
        from settings import Settings


        @job("{fn.replace('_', '-')}")
        def {fn}():
            fetch(Settings.{attr} + "/{s.path()}")
    ''')
    s.note("retry_wrapped", t, "DEP")


def p_quarter_end(s: Svc, t: Dest) -> None:
    s.need_http_util()
    env = f"{t.env}_URL"
    s.put_env(env, f"http://{t.name}:{t.port}")
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        import datetime
        import os

        from lib.http_util import post_json
        from runtime import clock, job

        TARGET = os.environ["{env}"]


        def _is_quarter_end(day):
            nxt = day + datetime.timedelta(days=1)
            return nxt.day == 1 and nxt.month in (1, 4, 7, 10)


        @job("{fn.replace('_', '-')}", every="1d")
        def {fn}():
            if not _is_quarter_end(clock.today()):
                return
            post_json(TARGET + "/quarter-close", {{"period": str(clock.today())}})
    ''')
    s.note("quarter_end", t, "DEP")


def p_dynamic_plugin(s: Svc, t: Dest, unused: Dest) -> None:
    chosen, other = s.rng.sample(["s3sink", "webhook", "archiver", "mirror"], 2)
    s.put_env("EXPORTER", chosen)
    s.files["plugins/__init__.py"] = ""
    s.files[f"plugins/{chosen}.py"] = d(f'''
        import requests


        def export(data):
            requests.put("http://{t.name}:{t.port}/upload", json=data, timeout=2)
    ''')
    s.files[f"plugins/{other}.py"] = d(f'''
        import requests


        def export(data):
            requests.post("http://{unused.name}:{unused.port}/hook", json=data, timeout=2)
    ''')
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        import importlib
        import os

        from runtime import job

        EXPORTER = os.environ.get("EXPORTER", "{other}")


        @job("{fn.replace('_', '-')}")
        def {fn}():
            importlib.import_module("plugins." + EXPORTER).export({{"rows": 10}})
    ''')
    s.note("dynamic_plugin", t, "DEP")
    s.note("plugin_unused", unused, "NONE")


# ---------------------------------------------------------------- mẫu dương máy quét làm được
def p_env_direct(s: Svc, t: Dest) -> None:
    env = f"{t.env}_EVENTS_URL"
    s.put_env(env, f"http://{t.name}:{t.port}/events")
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        import os

        import requests

        from runtime import job


        @job("{fn.replace('_', '-')}")
        def {fn}():
            requests.post(os.environ["{env}"], json={{"type": "{fn}"}}, timeout=2)
    ''')
    s.note("env_direct", t, "DEP")


def p_pg_env(s: Svc, t: Dest) -> None:
    env = f"{t.env}_DSN"
    s.put_env(env, f"host={t.name} port={t.port} dbname=app user=svc")
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        import os

        import psycopg

        from runtime import job


        @job("{fn.replace('_', '-')}")
        def {fn}():
            with psycopg.connect(os.environ["{env}"]) as conn:
                conn.execute("SELECT 1")
    ''')
    s.note("pg_env", t, "DEP")


def p_grpc_const(s: Svc, t: Dest) -> None:
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        import grpc

        from runtime import job

        TARGET = "{t.name}:{t.port}"


        @job("{fn.replace('_', '-')}")
        def {fn}():
            with grpc.insecure_channel(TARGET) as channel:
                channel.unary_unary("/{t.name}.v1.Api/Get")(b"")
    ''')
    s.note("grpc_const", t, "DEP")


# ---------------------------------------------------------------- mẫu âm
def n_unreferenced(s: Svc, t: Dest) -> None:
    mod, path = s.feature()
    live = s.ident("fn")
    dead = s.ident("fn") + "_v1"
    s.files[path] = d(f'''
        import requests

        from runtime import job


        @job("{live.replace('_', '-')}")
        def {live}():
            return sum(range(10))


        def {dead}():
            requests.post("http://{t.name}:{t.port}/{s.path()}", timeout=2)
    ''')
    s.note("unreferenced", t, "NONE")


def n_test_only(s: Svc, t: Dest) -> None:
    s.files[f"tests/test_{t.name.replace('-', '_')}.py"] = d(f'''
        import requests


        def test_{t.name.replace('-', '_')}_health():
            assert requests.get("http://{t.name}:{t.port}/health", timeout=2).status_code == 200
    ''')
    s.note("test_only", t, "NONE")


def n_flag_off(s: Svc, t: Dest) -> None:
    s.need_yaml()
    flag = f"{t.name.replace('-', '_')}_mirror"
    s.yaml_cfg["features"][flag] = False
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        import requests

        from runtime import job
        from settings import CFG


        def _mirror():
            requests.post("http://{t.name}:{t.port}/mirror", timeout=2)


        @job("{fn.replace('_', '-')}")
        def {fn}():
            if CFG["features"]["{flag}"]:
                _mirror()
    ''')
    s.note("flag_off", t, "NONE")


def n_legacy_dir(s: Svc, t: Dest) -> None:
    s.files["legacy/__init__.py"] = ""
    s.files[f"legacy/old_{t.name.replace('-', '_')}.py"] = d(f'''
        import requests

        ENDPOINT = "http://{t.name}:{t.port}/{s.path()}"


        def run():
            requests.post(ENDPOINT, timeout=2)
    ''')
    s.note("legacy_dir", t, "NONE")


def n_imported_unused(s: Svc, t: Dest) -> None:
    s.files.setdefault("lib/__init__.py", "")
    s.files["lib/textfmt.py"] = d(f'''
        import requests


        def fmt(value):
            return f"[{{value}}]"


        def alert_ops(message):
            requests.post("http://{t.name}:{t.port}/ops", json={{"msg": message}}, timeout=2)
    ''')
    mod, path = s.feature()
    fn = s.ident("fn")
    s.files[path] = d(f'''
        from lib.textfmt import fmt
        from runtime import job


        @job("{fn.replace('_', '-')}")
        def {fn}():
            return fmt("{fn}")
    ''')
    s.note("imported_unused", t, "NONE")


def n_dead_caller(s: Svc, t: Dest) -> None:
    s.need_http_util()
    mod, path = s.feature()
    live = s.ident("fn")
    dead = s.ident("fn") + "_backfill"
    s.files[path] = d(f'''
        from lib.http_util import post_json
        from runtime import job


        @job("{live.replace('_', '-')}")
        def {live}():
            return len("{live}")


        def {dead}():
            post_json("http://{t.name}:{t.port}/backfill", {{"all": True}})
    ''')
    s.note("dead_caller", t, "NONE")


EMIT = {
    "wrapper_chain": p_wrapper_chain, "client_class": p_client_class, "registry": p_registry,
    "yaml_config": p_yaml_config, "factory_redis": p_factory_redis, "retry_wrapped": p_retry_wrapped,
    "quarter_end": p_quarter_end, "env_direct": p_env_direct, "pg_env": p_pg_env, "grpc_const": p_grpc_const,
    "unreferenced": n_unreferenced, "test_only": n_test_only, "flag_off": n_flag_off, "legacy_dir": n_legacy_dir,
    "imported_unused": n_imported_unused, "dead_caller": n_dead_caller,
}


def _pool(kind: str) -> list[str]:
    return {"HTTP": HTTP_DESTS, "GRPC": GRPC_DESTS, "TCP_REDIS": REDIS_DESTS, "TCP_PG": PG_DESTS}[kind]


def build_service(name: str, rng: random.Random) -> Svc:
    s = Svc(name, rng)
    s.files["runtime.py"] = RUNTIME
    s.files["features/__init__.py"] = ""
    pos = rng.sample(POSITIVE_AGENT, rng.choice([2, 3]))
    pos += rng.sample(POSITIVE_STATIC, 1) if rng.random() < 0.6 else []
    neg = rng.sample(NEGATIVE, rng.choice([1, 2]))
    if "dead_caller" in neg and not ({"wrapper_chain", "quarter_end"} & set(pos)):
        neg.remove("dead_caller")
        neg.append(rng.choice([n for n in NEGATIVE if n not in neg and n != "dead_caller"]))
    # helper dùng chung: đôi khi 2 mẫu wrapper_chain trong cùng service -> 1 điểm gọi, 2 đích
    if "wrapper_chain" in pos and rng.random() < 0.4:
        pos.append("wrapper_chain")
    taken: set[str] = set()

    def pick(kind: str) -> Dest:
        choices = [x for x in _pool(kind) if x not in taken]
        dest = Dest(rng.choice(choices), kind)
        taken.add(dest.name)
        return dest

    for p in pos + neg:
        kind = KIND_OF.get(p, "HTTP")
        if p == "dynamic_plugin":
            p_dynamic_plugin(s, pick("HTTP"), pick("HTTP"))
        else:
            EMIT[p](s, pick(kind))
    if s.upstreams:
        ups = ",\n".join(f'    "{k}": "{v}"' for k, v in s.upstreams.items())
        s.settings_lines += ["", "UPSTREAMS = {\n" + ups + ",\n}"]
    if s.settings_lines:
        # gom import lên đầu, bỏ trùng
        imports = [l for l in dict.fromkeys(s.settings_lines) if l.startswith(("import ", "from "))]
        body = [l for l in s.settings_lines if not l.startswith(("import ", "from "))]
        s.files["settings.py"] = "\n".join(imports) + "\n" + "\n".join(body).rstrip() + "\n"
    if s.yaml_cfg:
        s.files["config.yaml"] = yaml.safe_dump(s.yaml_cfg, sort_keys=True)
    main_imports = "\n".join(f"import {m}  # noqa: F401" for m in s.imports)
    s.files["main.py"] = (f'"""{name}: điểm vào."""\n{main_imports}\nfrom runtime import serve\n\n'
                          'if __name__ == "__main__":\n    serve()\n')
    return s


def manifests(services: list[Svc]) -> list[dict]:
    docs = []
    used = {(e["destination"], e["port"]) for s in services for e in s.design}
    for name, port in sorted(used):
        docs.append({"apiVersion": "v1", "kind": "Service", "metadata": {"name": name, "namespace": NAMESPACE},
                     "spec": {"selector": {"app": name}, "ports": [{"port": port, "targetPort": port}]}})
    for s in services:
        env = [{"name": k, "value": v} for k, v in sorted(s.env.items())]
        if s.cm_env:
            cm = f"{s.name}-config"
            docs.append({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": cm, "namespace": NAMESPACE},
                         "data": dict(sorted(s.cm_env.items()))})
            env += [{"name": k, "valueFrom": {"configMapKeyRef": {"name": cm, "key": k}}} for k in sorted(s.cm_env)]
        docs.append({
            "apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": s.name, "namespace": NAMESPACE, "labels": {"app": s.name}},
            "spec": {"selector": {"matchLabels": {"app": s.name}}, "template": {
                "metadata": {"labels": {"app": s.name}},
                "spec": {"containers": [{"name": "app", "image": "d2-offline:none",
                                         "command": ["python", "/app/main.py"], "env": env}]}}}})
        docs.append({"apiVersion": "v1", "kind": "Service", "metadata": {"name": s.name, "namespace": NAMESPACE},
                     "spec": {"selector": {"app": s.name}, "ports": [{"port": 8080}]}})
    return docs


def generate(out: Path, seed: int, n: int) -> list[Svc]:
    rng = random.Random(seed)
    services = [build_service(name, random.Random(rng.getrandbits(32))) for name in SOURCE_NAMES[:n]]
    src = out / "src"
    for s in services:
        for rel, text in s.files.items():
            p = src / s.name / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    (out / "manifests.yaml").write_text(yaml.safe_dump_all(manifests(services), sort_keys=False), encoding="utf-8")
    design = {s.name: s.design for s in services}
    (out / "design.json").write_text(json.dumps({"seed": seed, "namespace": NAMESPACE, "services": design},
                                                indent=1), encoding="utf-8")
    return services


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=20261212)
    ap.add_argument("--services", type=int, default=20)
    args = ap.parse_args(argv)
    out = Path(args.out)
    if (out / "src").exists():
        import shutil
        shutil.rmtree(out / "src")
    services = generate(out, args.seed, args.services)
    pats = {}
    for s in services:
        for e in s.design:
            pats[e["pattern"]] = pats.get(e["pattern"], 0) + 1
    print(f"{len(services)} service, {sum(pats.values())} mẫu: {dict(sorted(pats.items()))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
