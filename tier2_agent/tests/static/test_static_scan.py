"""Lớp quét tĩnh [S] (TIER2_AGENT_V2.md mục 3): phân giải đích, khả năng chạy, gộp cạnh."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest
import yaml

from tier2_agent.static import (
    FAIL,
    OPAQUE,
    PASS,
    RESOLVED,
    UNKNOWN,
    UNRESOLVED,
    discover_services,
    load_cluster,
    scan_service,
)
from tier2_agent.static.call_graph import entry_files_from_commands
from tier2_agent.static.resolve import parse_address

NS = "shop"


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
    return root


def manifests(tmp_path: Path, env=None, env_from=None, configmaps=None, services=None, command=None,
              name="svc-a") -> Path:
    docs = []
    for cm_name, data in (configmaps or {}).items():
        docs.append({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": cm_name, "namespace": NS},
                     "data": data})
    container = {"name": "app", "image": "x", "env": env or []}
    if env_from:
        container["envFrom"] = env_from
    if command:
        container["command"] = command
    docs.append({"apiVersion": "apps/v1", "kind": "Deployment",
                 "metadata": {"name": name, "namespace": NS, "labels": {"app": name}},
                 "spec": {"template": {"metadata": {"labels": {"app": name}}, "spec": {"containers": [container]}}}})
    for svc, ports in (services or {"pay": [8080], "cart": [7070], "redis": [6379], "pg": [5432]}).items():
        docs.append({"apiVersion": "v1", "kind": "Service", "metadata": {"name": svc, "namespace": NS},
                     "spec": {"ports": [{"port": p} for p in ports]}})
    path = tmp_path / "manifests.yaml"
    path.write_text(yaml.safe_dump_all(docs), encoding="utf-8")
    return path


def scan(tmp_path, files, **kw):
    root = write(tmp_path / "src" / "svc-a", files)
    cluster = load_cluster([manifests(tmp_path, **kw)], default_namespace=NS)
    return scan_service("svc-a", root, cluster, NS)


def only(result):
    sites = [s for s in result.call_sites if not s.in_test]
    assert len(sites) == 1, [s.to_dict() for s in sites]
    return sites[0]


# ---------------------------------------------------------------- phân giải đích
def test_module_constant_and_fstring(tmp_path):
    r = scan(tmp_path, {"main.py": """
        import requests
        BASE = "http://pay.shop.svc.cluster.local:8080"
        def run():
            requests.post(f"{BASE}/charge", json={})
        if __name__ == "__main__":
            run()
    """})
    s = only(r)
    assert s.status == RESOLVED and s.kind == "HTTP"
    assert (s.target.service, s.target.namespace, s.target.port) == ("pay", NS, 8080)
    assert s.target.in_cluster is True and s.target.port_known is True
    assert s.address_trace[0].line == 2 and "BASE" in s.address_trace[0].quote
    assert s.reachability.status == PASS


def test_default_http_port_and_short_host(tmp_path):
    s = only(scan(tmp_path, {"main.py": """
        import requests
        requests.get("http://cart/items")
    """}))
    assert s.target.port == 80 and s.target.service == "cart" and s.target.port_known is False


def test_env_from_manifest(tmp_path):
    s = only(scan(tmp_path, {"main.py": """
        import os, requests
        URL = os.environ["PAY_URL"]
        requests.get(URL)
    """}, env=[{"name": "PAY_URL", "value": "http://pay:8080/"}]))
    assert s.status == RESOLVED and s.target.service == "pay"
    assert any(step.config == "env:PAY_URL" for step in s.address_trace)


def test_env_missing_without_default_is_unresolved(tmp_path):
    s = only(scan(tmp_path, {"main.py": """
        import os, requests
        requests.get(os.environ["NOPE"])
    """}))
    assert s.status == UNRESOLVED and "NOPE" in s.reason


def test_env_missing_with_default_uses_default(tmp_path):
    s = only(scan(tmp_path, {"main.py": """
        import os, requests
        requests.get(os.getenv("PAY_URL", "http://pay:8080"))
    """}))
    assert s.status == RESOLVED and s.target.port == 8080
    assert "mặc định" in s.address_trace[0].note


def test_env_from_secret_never_read(tmp_path):
    s = only(scan(tmp_path, {"main.py": """
        import os, psycopg
        psycopg.connect(os.environ["DSN"])
    """}, env=[{"name": "DSN", "valueFrom": {"secretKeyRef": {"name": "db", "key": "dsn"}}}]))
    assert s.status == UNRESOLVED and "Secret" in s.reason
    assert "dsn" not in json.dumps([t.to_dict() for t in s.address_trace]).lower().replace('"env:dsn"', "")


def test_configmap_ref_and_env_from(tmp_path):
    r = scan(tmp_path, {"main.py": """
        import os, requests
        requests.get(os.environ["A"])
        requests.get(os.environ["B"])
    """}, configmaps={"cm": {"A": "http://pay:8080", "B": "http://cart:7070"}},
        env=[{"name": "A", "valueFrom": {"configMapKeyRef": {"name": "cm", "key": "A"}}}],
        env_from=[{"configMapRef": {"name": "cm"}}])
    assert [s.target.service for s in r.call_sites] == ["pay", "cart"]


def test_self_attribute_and_settings_dict(tmp_path):
    r = scan(tmp_path, {"main.py": """
        import requests
        SETTINGS = {"cart_url": "http://cart:7070"}
        class Client:
            def __init__(self):
                self.url = "http://pay:8080"
            def charge(self):
                return requests.post(self.url)
        def items():
            return requests.get(SETTINGS["cart_url"] + "/items")
    """})
    assert {(s.target.service, s.target.port) for s in r.call_sites} == {("pay", 8080), ("cart", 7070)}


def test_cross_module_import_and_local_function(tmp_path):
    r = scan(tmp_path, {
        "config.py": 'PAY = "http://pay:8080"\n',
        "urls.py": """
            import os
            def cart_url():
                return os.getenv("CART", "cart:7070")
        """,
        "main.py": """
            import grpc, requests
            from config import PAY
            from urls import cart_url
            requests.get(PAY)
            grpc.insecure_channel(cart_url())
        """})
    got = {(s.kind, s.target.service, s.target.port) for s in r.call_sites}
    assert got == {("HTTP", "pay", 8080), ("GRPC", "cart", 7070)}


def test_function_parameter_is_question_for_agent(tmp_path):
    s = only(scan(tmp_path, {"main.py": """
        import requests
        def post(url, body):
            return requests.post(url, json=body)
    """}))
    assert s.status == UNRESOLVED and "tham số `url`" in s.reason


def test_opaque_sources(tmp_path):
    r = scan(tmp_path, {"main.py": """
        import requests, sys
        requests.get(input("url? "))
        requests.get(sys.argv[1])
    """})
    assert [s.status for s in r.call_sites] == [OPAQUE, OPAQUE]


def test_generated_stub_is_not_a_call_site(tmp_path):
    r = scan(tmp_path, {
        "demo_pb2_grpc.py": 'import grpc\nchannel = grpc.insecure_channel("cart:7070")\n',
        "main.py": """
            import grpc, demo_pb2_grpc
            with grpc.insecure_channel("cart.shop:7070") as ch:
                demo_pb2_grpc.CartStub(ch).Get(None)
        """})
    s = only(r)
    assert s.file == "main.py" and s.target.service == "cart" and r.skipped_stubs == ["demo_pb2_grpc.py"]


def test_redis_postgres_socket_forms(tmp_path):
    r = scan(tmp_path, {"main.py": """
        import redis, psycopg, socket
        from redis import Redis
        redis.Redis(host="redis", port=6379)
        Redis.from_url("redis://redis:6379/0")
        psycopg.connect("host=pg port=5432 dbname=app")
        psycopg.connect(host="pg")
        socket.create_connection(("pay", 8080))
    """})
    got = [(s.kind, s.target.service, s.target.port, s.target.protocol) for s in r.call_sites]
    assert got == [("REDIS", "redis", 6379, "TCP"), ("REDIS", "redis", 6379, "TCP"),
                   ("POSTGRES", "pg", 5432, "TCP"), ("POSTGRES", "pg", 5432, "TCP"),
                   ("SOCKET", "pay", 8080, "TCP")]


def test_session_and_httpx_base_url(tmp_path):
    r = scan(tmp_path, {"main.py": """
        import requests, httpx
        def a():
            with requests.Session() as s:
                s.get("http://pay:8080/x")
        CLIENT = httpx.Client(base_url="http://cart:7070")
        def b():
            CLIENT.get("/items")
    """})
    assert [(s.api, s.target.service) for s in r.call_sites] == [
        ("requests.Session.get", "pay"), ("httpx.Client.get", "cart")]


def test_external_and_unknown_hosts(tmp_path):
    r = scan(tmp_path, {"main.py": """
        import requests
        requests.get("https://api.stripe.com/v1")
        requests.get("http://ghost:9000")
    """})
    ext, ghost = r.call_sites
    assert ext.target.namespace is None and ext.target.in_cluster is False and ext.target.port == 443
    assert ghost.target.in_cluster is False


@pytest.mark.parametrize("kind,raw,expected", [
    ("GRPC", "dns:///cart:7070", ("cart", 7070)),
    ("GRPC", "cart", ("cart", None)),
    ("POSTGRES", "postgresql://u@pg.shop:5433/db", ("pg.shop", 5433)),
    ("REDIS", "redis://:pw@redis", ("redis", 6379)),
    ("HTTP", "pay:8080/x", ("pay", 8080)),
    ("REDIS", "unix:///tmp/r.sock", (None, None)),
])
def test_parse_address(kind, raw, expected):
    host, port, _ = parse_address(kind, raw)
    assert (host, port) == expected


# ---------------------------------------------------------------- khả năng chạy (E3)
def test_legacy_module_not_imported_is_fail(tmp_path):
    r = scan(tmp_path, {
        "main.py": 'from runtime import serve\nif __name__ == "__main__":\n    serve()\n',
        "legacy/old.py": 'import requests\ndef go():\n    requests.get("http://cart:7070")\n'})
    s = only(r)
    assert s.reachability.status == FAIL and "không được import" in s.reachability.reason
    assert r.edges[0].reachability == FAIL


def test_chain_through_imported_module_and_instance(tmp_path):
    r = scan(tmp_path, {
        "clients/pay.py": """
            import requests
            class PayClient:
                def __init__(self, url):
                    self.url = url
                def charge(self):
                    requests.post(self.url)
        """,
        "jobs.py": """
            from clients.pay import PayClient
            CLIENT = PayClient("http://pay:8080")
            def run_jobs():
                CLIENT.charge()
        """,
        "main.py": """
            import jobs
            if __name__ == "__main__":
                jobs.run_jobs()
        """})
    s = only(r)
    assert s.status == UNRESOLVED   # self.url gán từ tham số -> câu hỏi cho agent
    assert s.reachability.status == PASS
    symbols = [step.symbol for step in s.reachability.chain]
    assert symbols == ["<main>", "<main>", "run_jobs", "PayClient.charge"]
    assert s.reachability.chain[-1].note == "điểm gọi"


def test_function_never_referenced_is_fail(tmp_path):
    s = only(scan(tmp_path, {"main.py": """
        import requests
        def unused_export():
            requests.get("http://pay:8080")
        if __name__ == "__main__":
            print("hi")
    """}))
    assert s.reachability.status == FAIL and "không được gọi" in s.reachability.reason


def test_dynamic_dispatch_gives_unknown_not_fail(tmp_path):
    s = only(scan(tmp_path, {"main.py": """
        import requests, sys
        def task_sync():
            requests.get("http://pay:8080")
        if __name__ == "__main__":
            getattr(sys.modules[__name__], "task_" + sys.argv[1])()
    """}))
    assert s.reachability.status == UNKNOWN


def test_callback_reference_and_registration_decorator(tmp_path):
    r = scan(tmp_path, {"main.py": """
        import threading, requests
        from flask import Flask
        app = Flask(__name__)
        def worker():
            requests.get("http://pay:8080")
        @app.route("/x")
        def handler():
            return requests.get("http://cart:7070").text
        if __name__ == "__main__":
            threading.Thread(target=worker).start()
    """})
    assert [s.reachability.status for s in r.call_sites] == [PASS, PASS]
    assert "decorator" in r.call_sites[1].reachability.reason


def test_wrapper_decorator_is_not_an_entry(tmp_path):
    s = only(scan(tmp_path, {"main.py": """
        import requests
        from tenacity import retry
        @retry
        def old():
            requests.get("http://pay:8080")
        if __name__ == "__main__":
            pass
    """}))
    assert s.reachability.status == FAIL


def test_test_files_flagged_and_excluded_from_edges(tmp_path):
    r = scan(tmp_path, {
        "main.py": 'if __name__ == "__main__":\n    pass\n',
        "tests/test_pay.py": 'import requests\ndef test_x():\n    requests.get("http://pay:8080")\n'})
    assert r.call_sites[0].in_test and r.call_sites[0].reachability.status == FAIL
    assert r.edges == []


def test_entry_from_container_command(tmp_path):
    r = scan(tmp_path, {"app/server.py": """
        import requests
        requests.get("http://pay:8080")
    """}, command=["python", "/srv/app/server.py"])
    assert r.entry_modules == ["app.server"]
    assert r.call_sites[0].reachability.status == PASS


def test_no_entry_point_gives_unknown(tmp_path):
    s = only(scan(tmp_path, {"lib.py": 'import requests\ndef f():\n    requests.get("http://pay:8080")\n'}))
    assert s.reachability.status == UNKNOWN


def test_entry_files_from_commands():
    assert entry_files_from_commands([["python", "-m", "pkg.worker"], ["gunicorn", "web.app:app", "-w", "2"],
                                      ["sh", "-c", "python /srv/main.py --x"]]) == [
        "pkg/worker.py", "web/app.py", "/srv/main.py"]


# ---------------------------------------------------------------- gộp cạnh, nạp manifest
def test_edges_aggregate_sites_and_keep_best_reachability(tmp_path):
    r = scan(tmp_path, {
        "main.py": """
            import requests
            def a():
                requests.get("http://pay:8080/a")
            if __name__ == "__main__":
                a()
        """,
        "legacy/old.py": 'import requests\nrequests.get("http://pay:8080/b")\n'})
    assert len(r.edges) == 1
    e = r.edges[0]
    assert len(e.site_ids) == 2 and e.reachability == PASS and e.protocol == "HTTP" and e.port == 8080


def test_discover_services_layouts(tmp_path):
    write(tmp_path / "t1" / "a", {"main.py": ""})
    write(tmp_path / "t2" / "b", {"main.py": ""})
    assert set(discover_services(tmp_path, layout="trial")) == {"a", "b"}
    write(tmp_path / "t3" / "a", {"main.py": ""})
    with pytest.raises(ValueError):
        discover_services(tmp_path, layout="trial")


def test_load_cluster_from_kubectl_json_and_cronjob(tmp_path):
    dump = {"kind": "List", "items": [
        {"kind": "Service", "metadata": {"name": "pay", "namespace": NS}, "spec": {"ports": [{"port": 80}]}},
        {"kind": "CronJob", "metadata": {"name": "close", "namespace": NS},
         "spec": {"schedule": "0 0 L * *", "jobTemplate": {"spec": {"template": {
             "metadata": {"labels": {"app": "close"}},
             "spec": {"containers": [{"name": "c", "command": ["python", "close.py"],
                                      "env": [{"name": "X", "value": "1"}]}]}}}}}},
        {"kind": "ServiceEntry", "metadata": {"name": "se"}, "spec": {"hosts": ["api.stripe.com"]}},
    ]}
    p = tmp_path / "dump.json"
    p.write_text(json.dumps(dump))
    c = load_cluster([p], default_namespace=NS)
    assert c.service_ports(NS, "pay") == [80]
    cj = c.cronjobs_for("close")[0]
    assert cj.schedule == "0 0 L * *" and cj.env["X"].value == "1" and cj.commands == [["python", "close.py"]]
    assert "api.stripe.com" in c.service_entry_hosts


def test_syntax_error_recorded_not_raised(tmp_path):
    r = scan(tmp_path, {"main.py": "def (:\n", "ok.py": 'import requests\nrequests.get("http://pay:8080")\n'})
    assert "main.py" in r.parse_errors and len(r.call_sites) == 1


# ---------------------------------------------------------------- phân giải: các dạng biểu thức
@pytest.mark.parametrize("body,status,service_or_reason", [
    ('HOST = "pay"\nrequests.get("http://%s:%d" % (HOST, 8080))', RESOLVED, "pay"),
    ('requests.get("http://{h}:{p}".format(h="pay", p=8080))', RESOLVED, "pay"),
    ('requests.get(os.getenv("A") or "http://pay:8080")', RESOLVED, "pay"),
    ('requests.get(os.getenv("A") or os.getenv("B"))', UNRESOLVED, "`A`"),
    ('requests.get("http://pay" if X else "http://cart")', UNRESOLVED, "điều kiện"),
    ('PAIR = ("http://pay:8080", 1)\nrequests.get(PAIR[0])', RESOLVED, "pay"),
    ('class C:\n    URL = "http://pay:8080"\nrequests.get(C.URL)', RESOLVED, "pay"),
    ('import settings\nrequests.get(settings.PAY)', RESOLVED, "pay"),
    ('import settings\nrequests.get(settings.Cfg.CART)', RESOLVED, "cart"),
    ('requests.get(str("http://pay:8080").strip())', RESOLVED, "pay"),
    ('socket.create_connection(("pay", int("8080")))', RESOLVED, "pay"),
    ('requests.get(getattr(cfg, name))', OPAQUE, "getattr"),
    ('import importlib\nrequests.get(importlib.import_module(m).URL)', UNRESOLVED, "thuộc tính"),
    ('requests.get(load())', UNRESOLVED, "load()"),
    ('def u(x):\n    return x\nrequests.get(u("a"))', UNRESOLVED, "tham số"),
    ('def u():\n    if X:\n        return "http://a"\n    return "http://b"\nrequests.get(u())', UNRESOLVED, "2 lệnh return"),
    ('from vendor.cfg import URL\nrequests.get(URL)', UNRESOLVED, "vendor.cfg.URL"),
    ('requests.get(os.environ[KEY])', UNRESOLVED, "không phải hằng"),
    ('requests.get(None)', UNRESOLVED, "None"),
    ('requests.get(SETTINGS["missing"])\nSETTINGS = {"a": 1}', UNRESOLVED, "missing"),
    ('def f():\n    url = "http://pay:8080"\n    url += "/x"\n    requests.get(url)', UNRESOLVED, "augassign"),
    ('def f():\n    for url in URLS:\n        requests.get(url)', UNRESOLVED, "loop"),
    ('def f():\n    url = "http://a:1"\n    url = "http://pay:8080"\n    requests.get(url)', RESOLVED, "pay"),
    ('class K:\n    def a(self):\n        self.u = "http://a"\n    def b(self):\n        self.u = "http://b"\n'
     '    def c(self):\n        requests.get(self.u)', UNRESOLVED, "2 nơi"),
    ('requests.request("GET", "http://pay:8080")', RESOLVED, "pay"),
    ('import urllib.request\nurllib.request.urlopen(urllib.request.Request("http://pay:8080"))', RESOLVED, "pay"),
    ('redis.Redis()', UNRESOLVED, "localhost"),
    ('redis.Redis(host="redis", port="x")', UNRESOLVED, "không phải số"),
    ('socket.create_connection(ADDR)', UNRESOLVED, "ADDR"),
])
def test_resolve_expression_forms(tmp_path, body, status, service_or_reason):
    files = {"main.py": "import os, requests, redis, socket\n" + body + "\n",
             "settings.py": 'PAY = "http://pay:8080"\nclass Cfg:\n    CART = "http://cart:7070"\n'}
    r = scan(tmp_path, files)
    sites = [s for s in r.call_sites if s.file == "main.py"]
    assert len(sites) == 1, [s.to_dict() for s in sites]
    s = sites[0]
    assert s.status == status, s.to_dict()
    if status == RESOLVED:
        assert s.target.service == service_or_reason
    else:
        assert service_or_reason in s.reason, s.reason
