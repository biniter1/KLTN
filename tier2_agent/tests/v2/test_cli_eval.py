"""CLI quét tĩnh + bảng archetype."""

from __future__ import annotations

import json

from tier2_agent.static.cli import main

from ..static.test_static_scan import NS, manifests, write


def test_cli_trial_layout_with_gt(tmp_path, capsys):
    write(tmp_path / "src" / "trial-01" / "svc-a", {
        "main.py": 'import requests\nfrom rt import job\n@job("c1")\ndef a():\n    requests.get("http://pay:8080")\n'
                   'if __name__ == "__main__":\n    pass\n',
        "legacy/old.py": 'import requests\ndef b():\n    requests.get("http://cart:7070")\n'})
    gt = tmp_path / "gt"
    gt.mkdir()
    (gt / "trial-01.json").write_text(json.dumps([
        {"edge_id": "c1", "trial_id": "trial-01", "archetype": "A1_STRONG", "label": "DEP",
         "source": "svc-a", "destination": "pay", "protocol": "HTTP"},
        {"edge_id": "c2", "trial_id": "trial-01", "archetype": "A6_STALE", "label": "NONE",
         "source": "svc-a", "destination": "cart", "protocol": "HTTP"},
        {"edge_id": "c3", "trial_id": "trial-01", "archetype": "A5_DORMANT_CODE", "label": "DEP",
         "source": "svc-a", "destination": "redis", "protocol": "TCP"}]))
    out = tmp_path / "o.json"
    assert main(["--src", str(tmp_path / "src"), "--layout", "trial", "--manifests",
                 str(manifests(tmp_path)), "--namespace", NS, "--out", str(out), "--gt-dir", str(gt)]) == 0
    text = capsys.readouterr().out
    assert "A1_STRONG  DEP  R  1" in text and "A6_STALE  NONE  Q  1" in text
    assert "A5_DORMANT_CODE  DEP  MISSING  1" in text
    data = json.loads(out.read_text())
    assert data["b1_source_only"]["groups"] == {"R": 1, "Q": 1, "X": 0}


def test_v2_run_dry_run_cli(tmp_path, capsys):
    from tier2_agent.v2.run import main as run_main

    write(tmp_path / "src" / "trial-01" / "svc-a", {
        "main.py": 'import requests\ndef f(u):\n    requests.get(u)\nif __name__ == "__main__":\n    f("x")\n'})
    out = tmp_path / "o"
    assert run_main(["--src", str(tmp_path / "src"), "--layout", "trial", "--manifests", str(manifests(tmp_path)),
                     "--namespace", NS, "--out", str(out), "--dry-run", "--trial-dir", str(tmp_path / "none")]) == 0
    text = capsys.readouterr().out
    assert "1 câu hỏi" in text and "UNRESOLVED_SITE" in text
    summary = json.loads((out / "summary.json").read_text())
    assert summary["trials"][0]["questions"] == 1 and summary["model"] is None
    assert json.loads((out / "trial-01" / "questions.json").read_text())[0]["kind"] == "UNRESOLVED_SITE"
