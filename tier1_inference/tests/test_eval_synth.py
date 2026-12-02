"""eval_synth.py — đánh giá đợt dữ liệu mới (GT 3 nhãn, McNemar theo cạnh, Wilson)."""

import json

import pytest

from tier1.eval_synth import evaluate_dir, evaluate_trial, format_markdown, mcnemar_exact, summarize, wilson
from tier1.experiment import TrialInput
from tier1.schema import ConfigFinding
from tier1.trial_io import LoadedTrial

from .conftest import NS, make_config_evidence, make_series


def pk(src, dst):
    return f"{NS}|{src}|{NS}|{dst}"


def _trial():
    series = [
        make_series(source="otter-api", dest="cartservice", count=60000, distinct_days=7),          # A1 DEP
        make_series(source="otter-api", dest="adservice", count=4, distinct_days=1,
                    last_seen_days_ago=4.0),                                                        # A7 NONE (lạc)
        make_series(source="lynx-svc", dest="kube-dns", protocol="TCP", port=53, path=None,
                    count=900, distinct_days=7),                                                    # cặp lạ
    ]
    config = [make_config_evidence(source="lynx-svc", dest="currencyservice",
                                   finding=ConfigFinding.FOUND_STRUCTURAL)]                          # A4 DEP
    labels = {
        pk("otter-api", "cartservice"): {"label": "DEP", "archetype": "A1_STRONG"},
        pk("otter-api", "adservice"): {"label": "NONE", "archetype": "A7_SPURIOUS"},
        pk("lynx-svc", "currencyservice"): {"label": "DEP", "archetype": "A4_DORMANT_CONFIG"},
        pk("lynx-svc", "paymentservice"): {"label": "DEP", "archetype": "A5_DORMANT_CODE"},        # vô hình
    }
    gt = {tuple(k.split("|")): v["label"] == "DEP" for k, v in labels.items() if v["label"] != "ALLOW_NONDEP"}
    return LoadedTrial(trial=TrialInput("trial-01", series, config, gt), labels=labels)


def test_wilson_bounds():
    assert wilson(0, 0).n == 0
    w = wilson(9, 12)
    assert (round(w.low, 2), round(w.high, 2)) == (0.47, 0.91)
    assert wilson(0, 10).low == 0.0 and wilson(10, 10).high == 1.0


def test_mcnemar_exact():
    assert mcnemar_exact([True] * 5, [True] * 5).p_value == 1.0
    r = mcnemar_exact([True] * 6, [False] * 6)
    assert (r.a_only, r.b_only) == (6, 0) and r.p_value == pytest.approx(2 / 64)
    assert mcnemar_exact([True] * 5 + [False], [False] * 5 + [True]).p_value == pytest.approx(14 / 64)
    with pytest.raises(ValueError):
        mcnemar_exact([True], [])


def test_per_edge_outcomes_separate_tier1_and_b1():
    outcomes, extra = evaluate_trial(_trial())
    by = {o.archetype: o for o in outcomes}
    assert by["A1_STRONG"].allowed == {"tier1": True, "b1": True, "b2": True}
    # lưu lượng lạc: B1 tự cho phép (FP), Tầng 1 đưa vào review chứ không tự cho phép
    assert by["A7_SPURIOUS"].allowed["b1"] is True and by["A7_SPURIOUS"].allowed["tier1"] is False
    assert by["A7_SPURIOUS"].reached["tier1"] is True
    # chỉ có config: Tầng 1 đưa tới admin, B1 không thấy
    assert by["A4_DORMANT_CONFIG"].reached == {"tier1": True, "b1": False, "b2": False}
    # chỉ có code: vô hình với mọi phương pháp (giới hạn đã ghi)
    assert not any(by["A5_DORMANT_CODE"].reached.values())
    assert extra["tier1"]["unlabeled"] == [pk("lynx-svc", "kube-dns")]


def test_summary_and_markdown():
    outcomes, extra = evaluate_trial(_trial())
    rep = summarize(outcomes, {"trial-01": extra})
    t1, b1 = rep["methods"]["tier1"], rep["methods"]["b1"]
    assert (t1["dep_reached"]["k"], t1["dep_reached"]["n"], t1["dep_missed"]) == (2, 3, 1)
    assert (b1["dep_reached"]["k"], b1["dep_missed"]) == (1, 2)
    assert (t1["none_allow_fp"]["k"], b1["none_allow_fp"]["k"]) == (0, 1)
    assert rep["mcnemar"]["tier1_vs_b1"]["dep_reached"]["a_only"] == 1
    assert rep["by_archetype"]["A4_DORMANT_CONFIG"]["tier1_reached"] == 1
    md = format_markdown(rep)
    assert "McNemar tier1_vs_b1" in md and "Cặp chưa có nhãn" in md


def test_evaluate_dir_rejects_old_format(tmp_path):
    (tmp_path / "trial-01.json").write_text(json.dumps({
        "trial_id": "trial-01", "traffic_series": [], "config_evidence": [], "ground_truth": {}}))
    with pytest.raises(ValueError, match="đợt cũ"):
        evaluate_dir(tmp_path)
