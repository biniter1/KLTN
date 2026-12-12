"""Chỉ số và chấm điểm (TIER2_AGENT_V2.md mục 9.2)."""

from __future__ import annotations

import json

from tier2_agent.eval.metrics import MISSING, GTEdge, by_group, cluster_bootstrap, compute
from tier2_agent.eval.report import load_gt_dir, load_gt_file, main as report_main, score

GT = [
    GTEdge("a", "pay", "HTTP", "DEP", "p1", "s1"),
    GTEdge("a", "cart", "HTTP", "DEP", "p1", "s1"),
    GTEdge("b", "db", "TCP", "DEP", "p2", "s2"),
    GTEdge("b", "old", "HTTP", "NONE", "n1", "s2"),
    GTEdge("c", "mon", "HTTP", "ALLOW_NONDEP", "n2", "s3"),
]


def test_compute_definitions():
    groups = {("a", "pay", "HTTP"): "R", ("a", "cart", "HTTP"): "Q", ("b", "db", "TCP"): "X",
              ("b", "old", "HTTP"): "R", ("c", "mon", "HTTP"): MISSING}
    m = compute(GT, groups, [(("z", "y", "HTTP"), "R"), (("z", "w", "HTTP"), "Q")], open_questions=4)
    assert m["candidate_recall"] == 1.0
    assert abs(m["retained_recall"] - 2 / 3) < 1e-9
    assert abs(m["recall_R"] - 1 / 3) < 1e-9
    assert abs(m["unsafe_exclusion_rate"] - 1 / 3) < 1e-9
    assert abs(m["precision_R"] - 1 / 3) < 1e-9      # R: pay(DEP), old(NONE), 1 ngoài GT
    assert m["none_in_R"] == 1 and m["admin_workload_Q"] == 2 and m["open_questions"] == 4
    assert m["allow_retained_recall"] == 0.5
    rows = by_group(GT, groups)
    assert ("p1", "DEP", 1, 1, 0, 0) in rows and ("n2", "ALLOW_NONDEP", 0, 0, 0, 1) in rows


def test_bootstrap_interval_contains_point_estimate():
    groups = {g.key: ("R" if g.label == "DEP" else "Q") for g in GT}
    lo, hi = cluster_bootstrap(GT, groups, lambda m: m["recall_R"], n=300)
    assert lo <= 1.0 <= hi
    assert cluster_bootstrap(GT[:1], groups, lambda m: m["recall_R"]) is None


def test_report_scores_run_dir(tmp_path, capsys):
    gt_file = tmp_path / "gt.json"
    gt_file.write_text(json.dumps({"edges": [
        {"source": "a", "destination": "pay", "protocol": "HTTP", "label": "DEP", "pattern": "p1"},
        {"source": "b", "destination": "old", "protocol": "HTTP", "label": "NONE", "pattern": "n1"}]}))
    run = tmp_path / "run" / "all"
    run.mkdir(parents=True)
    for cfg, grp in (("B1", "Q"), ("B4", "R")):
        (run / f"result_{cfg}_rep1.json").write_text(json.dumps({"candidates": [
            {"source": "a", "destination": "pay", "protocol": "HTTP", "decision": {"group": grp}}],
            "open_questions": ["q1"] if cfg == "B1" else []}))
    rep = score(tmp_path / "run", load_gt_file(gt_file), bootstrap=50)
    assert rep["B1_rep1"]["metrics"]["recall_R"] == 0.0 and rep["B4_rep1"]["metrics"]["recall_R"] == 1.0
    assert rep["B1_rep1"]["metrics"]["open_questions"] == 1
    assert report_main(["--run-dir", str(tmp_path / "run"), "--gt-file", str(gt_file), "--bootstrap", "20"]) == 0
    assert "B4_rep1" in capsys.readouterr().out and (tmp_path / "run" / "report.json").exists()
    assert report_main(["--run-dir", str(tmp_path / "empty"), "--gt-file", str(gt_file)]) == 1


def test_load_gt_dir(tmp_path):
    (tmp_path / "trial-01.json").write_text(json.dumps([
        {"trial_id": "trial-01", "edge_id": "c1", "archetype": "A1", "label": "DEP",
         "source": "a", "destination": "b", "protocol": "HTTP"}]))
    g = load_gt_dir(tmp_path)[0]
    assert (g.group, g.cluster, g.label) == ("A1", "trial-01", "DEP")
