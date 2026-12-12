"""Đợt dữ liệu mới (DOT_DU_LIEU_MOI.md): synth_pool, codegen, render_synth, runtime."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import Counter
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SYN = Path(__file__).resolve().parent.parent / "synthetic"
sys.path.insert(0, str(SYN))
sys.path.insert(0, str(SYN / "runtime"))

import codegen  # noqa: E402
import render_synth  # noqa: E402
import synth_runtime  # noqa: E402
from synth_pool import (  # noqa: E402
    Archetype, Label, TRIAL_COMPOSITION, generate_trials, write_outputs,
)

START = date(2026, 12, 8)


@pytest.fixture(scope="module")
def trials():
    return generate_trials(15, window_start=START)


@pytest.fixture(scope="module")
def build(tmp_path_factory, trials):
    out = tmp_path_factory.mktemp("build")
    write_outputs(trials, out)
    codegen.generate(trials, out)
    return out


def test_deterministic():
    a = generate_trials(3, window_start=START)
    b = generate_trials(3, window_start=START)
    assert [e.pair_key() for t in a for e in t.edges] == [e.pair_key() for t in b for e in t.edges]


def test_fixed_composition_and_labels(trials):
    for t in trials:
        kinds = Counter(e.archetype for e in t.edges)
        expected = Counter(TRIAL_COMPOSITION) + Counter([Archetype.NOISE_HEALTH, Archetype.NOISE_MONITOR])
        assert kinds == expected
        labels = Counter(e.label for e in t.edges)
        assert labels == {Label.DEP: 6, Label.NONE: 2, Label.ALLOW_NONDEP: 2}


def test_no_overlap_between_trials(trials):
    names = [s.name for t in trials for s in t.services]
    assert len(names) == len(set(names)) == 90
    pairs = [e.pair_key() for t in trials for e in t.edges]
    assert len(pairs) == len(set(pairs)) == 150


@pytest.mark.parametrize("arch,dates_n,in_config,code", [
    (Archetype.STRONG, 7, True, "main"),
    (Archetype.STRONG_TCP, 7, True, "main"),
    (Archetype.DORMANT_CONFIG, 0, True, "rare"),
    (Archetype.DORMANT_CODE, 0, False, "rare"),
    (Archetype.STALE, 0, True, "legacy"),
    (Archetype.SPURIOUS, 1, False, "legacy"),
])
def test_archetype_shape(trials, arch, dates_n, in_config, code):
    for e in (e for t in trials for e in t.edges if e.archetype == arch):
        assert len(e.active_dates) == dates_n and e.in_config == in_config and e.code_location == code


def test_sparse_is_low_volume_and_has_no_config(trials):
    sparse = [e for t in trials for e in t.edges if e.archetype == Archetype.SPARSE]
    assert len(sparse) == 30
    for e in sparse:
        assert 1 <= len(e.active_dates) <= 2 and e.expected_requests() <= 480 and not e.in_config
    assert all(e.protocol == "TCP" for t in trials for e in t.edges if e.archetype == Archetype.STRONG_TCP)


def _main(build, trial_id, svc):
    return (build / "src" / trial_id / svc / "main.py").read_text(encoding="utf-8")


def test_generated_code_compiles(build):
    files = list((build / "src").rglob("*.py"))
    assert len(files) >= 90
    for f in files:
        compile(f.read_text(encoding="utf-8"), str(f), "exec")


def test_code_matches_archetype(build, trials):
    for t in trials:
        for svc in t.services:
            main = _main(build, t.trial_id, svc.name)
            legacy = "".join(p.read_text() for p in (build / "src" / t.trial_id / svc.name).glob("legacy/*.py"))
            for e in svc.edges:
                if e.code_location in ("main", "rare"):
                    assert f'@job("{e.edge_id}"' in main
                    if e.env_var:
                        assert e.env_var in main
                    else:
                        assert e.destination in main            # địa chỉ hardcode trong code
                    assert ('schedule="quarterly"' in main.split(f'@job("{e.edge_id}"')[1][:40]) == \
                        (e.code_location == "rare")
                elif e.code_location == "legacy":
                    assert e.destination not in main and (e.env_var or e.destination) in legacy
                    assert "import legacy" not in main and "from legacy" not in main  # không được import


def test_harness_plan_outside_source_and_without_destinations(build, trials):
    assert not list((build / "src").rglob("*.json")) or all(
        p.parent.name == ".github" for p in (build / "src").rglob("*.json"))
    for t in trials:
        for svc in t.services:
            plan = json.loads((build / "plans" / t.trial_id / f"{svc.name}.json").read_text())
            for e in svc.edges:
                if e.archetype == Archetype.SPURIOUS:
                    assert plan["bursts"][0]["count"] == e.burst_count     # đích CHỈ ở đây
                elif e.code_location == "rare" or not e.active_dates:
                    assert e.edge_id not in plan["jobs"]
                else:
                    assert plan["jobs"][e.edge_id]["dates"] == e.active_dates
            assert all(e.destination not in json.dumps(plan["jobs"]) for e in svc.edges)


def test_frontend_called_on_real_path(trials):
    for e in (e for t in trials for e in t.edges if e.destination == "frontend"):
        assert codegen.call_spec(e)["url"].endswith("/product/OLJCESPC7Z")


def test_render_env_only_for_in_config_edges(build, trials):
    manifest = json.loads((build / "manifest.json").read_text())
    docs = render_synth.render(manifest)
    deps = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Deployment"}
    assert {"redis-store", "postgres-store"} <= deps.keys()
    for t in trials:
        for svc in t.services:
            spec = deps[svc.name]["spec"]["template"]["spec"]
            c = spec["containers"][0]
            env_text = json.dumps(c["env"]) + json.dumps(c["command"])
            assert spec["serviceAccountName"] == svc.name and c["imagePullPolicy"] == "IfNotPresent"
            for e in svc.edges:
                if e.in_config:
                    assert e.env_var in env_text and e.destination in env_text
                elif not any(o.destination == e.destination and o.in_config for o in svc.edges):
                    assert e.destination not in env_text                    # không lộ qua config
            labels = deps[svc.name]["spec"]["template"]["metadata"]["labels"]
            assert labels["test-harness"] == "true"
            assert (labels.get("app.kubernetes.io/name") == "vmagent") == (svc.role == "scraper")
            assert ("PGPASSWORD" in env_text) == any(e.destination == "postgres-store" for e in svc.edges)
    assert render_synth.to_yaml(docs).count("kind: Deployment") == 92


def test_runtime_is_active_window():
    entry = {"dates": ["2026-12-09"], "minutes": 60, "start_minute": 120}
    at = lambda h, m: datetime(2026, 12, 9, h, m, tzinfo=timezone.utc)  # noqa: E731
    assert synth_runtime.is_active(entry, at(2, 0)) and synth_runtime.is_active(entry, at(2, 59))
    assert not synth_runtime.is_active(entry, at(3, 0)) and not synth_runtime.is_active(entry, at(1, 59))
    assert not synth_runtime.is_active(entry, datetime(2026, 12, 10, 2, 30, tzinfo=timezone.utc))


def test_runtime_runs_external_job_against_real_http(tmp_path, monkeypatch):
    hits = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    now = datetime.now(timezone.utc)
    plan = {"jobs": {"t1": {"dates": [now.date().isoformat()], "rpm": 60, "minutes": 1440}}, "bursts": []}
    entry = plan["jobs"]["t1"]
    assert synth_runtime.is_active(entry, now)
    import requests

    url = f"http://127.0.0.1:{srv.server_address[1]}/api/v1/x"
    fn = lambda: requests.get(url, timeout=2).raise_for_status()  # noqa: E731
    t = threading.Thread(target=synth_runtime._run_minute, args=(fn, 60), daemon=True)
    t.start()
    time.sleep(2.5)
    srv.shutdown()
    assert len(hits) >= 2 and synth_runtime._STATS["ok"] >= 2


def test_burst_spans_several_prometheus_scrapes():
    """A7: đợt nhỏ nhất (3 request) phải kéo dài >= 2 chu kỳ scrape (15 s), nếu không series mới
    xuất hiện rồi đứng yên trong 1 lần scrape và increase() trả 0."""
    from synth_pool import generate_trials

    scrape = 15
    smallest = min(e.burst_count for t in generate_trials(15, window_start=date(2026, 12, 11))
                   for s in t.services for e in s.edges if e.burst_count)
    assert (smallest - 1) * synth_runtime.BURST_GAP_SECONDS >= 2 * scrape
