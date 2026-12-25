#!/usr/bin/env python3
"""So sánh Config Evidence Collector (LLM, gpt-4o-mini) với baseline regex v1 trên đợt Oracle.

Không gọi LLM: kết quả LLM lấy nguyên từ `config_evidence` trong file trial đã thu trên cụm
Oracle (infra/trial_data_dot2). Baseline regex chạy offline trên CÙNG manifest, dựng lại bằng
`synthetic/codegen.py` + `render_synth.py` (tất định, không phụ thuộc window) + manifest Online
Boutique v0.10.2. Script tự kiểm manifest dựng lại có đúng là cái đã chạy: mọi đoạn trích
(quote) của LLM phải xuất hiện trong env của service nguồn.

Nhãn đúng: cạnh `in_config=True` trong manifest.json (A1, A2, A4, A6 — địa chỉ đích nằm trong
env). Đơn vị so: cặp (service nguồn, service đích). Câu hỏi là "đọc config có ra đúng cặp",
không phải "cặp có là phụ thuộc thật" (A6 là NONE nhưng địa chỉ có trong config).

Baseline v1 chỉ nhận pod có nhãn `security.istio.io/canonical-name` (giả định sidecar
injection). Cụm Oracle chạy ambient nên pod không có nhãn đó -> chạy 2 chế độ:
  nguyen_trang  đúng như v1 (bỏ qua pod thiếu nhãn)
  bu_nhan       gán nhãn đó = canonical Istio suy ra (app.kubernetes.io/name -> app), để so
                riêng khả năng ĐỌC địa chỉ

  python3 scripts/14_config_baseline_compare.py --synth-yaml S.yaml --manifest-json M.json \\
      --ob-yaml ob.yaml --trial-dir trial_data_dot2 --out ../results/dot2/config_compare.json
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tier1_inference"))
from tier1.config_collector import regex_baseline as rb  # noqa: E402

NS = "shared-eval"
CANON_KEYS = ("service.istio.io/canonical-name", "app.kubernetes.io/name", "app")


def canonical(labels: dict, name: str) -> str:
    for k in CANON_KEYS:
        if labels.get(k):
            return labels[k]
    return name


def build_reader(docs: list[dict], fill_label: bool) -> tuple[rb.FakeK8sReader, dict]:
    pods, services, cms, envs = [], [], [], {}
    for d in docs:
        kind, meta = d.get("kind"), d.get("metadata") or {}
        ns = meta.get("namespace") or NS
        if kind in ("Deployment", "StatefulSet"):
            tpl = d["spec"]["template"]
            labels = dict(tpl["metadata"].get("labels") or {})
            name = meta["name"]
            canon = canonical(labels, name)
            if fill_label:
                labels.setdefault("security.istio.io/canonical-name", canon)
            containers = []
            for c in tpl["spec"].get("containers") or []:
                env = {e["name"]: e["value"] for e in c.get("env") or [] if "value" in e}
                envs.setdefault(canon, {}).update(env)
                containers.append(rb.ContainerSpec(
                    name=c["name"], env=env,
                    env_from_configmap_names=[x["configMapRef"]["name"] for x in c.get("envFrom") or [] if "configMapRef" in x],
                    command=list(c.get("command") or []), args=list(c.get("args") or [])))
            pods.append(rb.PodInfo(name=name, namespace=ns, service_account_name=tpl["spec"].get("serviceAccountName") or "default",
                                   labels=labels, containers=containers))
        elif kind == "Service":
            services.append(rb.ServiceInfo(name=meta["name"], namespace=ns, selector=(d.get("spec") or {}).get("selector")))
        elif kind == "ConfigMap":
            cms.append(rb.ConfigMapInfo(name=meta["name"], namespace=ns, data=d.get("data") or {}))
    return rb.FakeK8sReader(pods=pods, services=services, configmaps=cms, endpoints=[]), envs


def prf(pred: set, truth: set) -> dict:
    tp = len(pred & truth)
    return {"tp": tp, "fp": len(pred - truth), "fn": len(truth - pred),
            "recall": tp / len(truth) if truth else None, "precision": tp / len(pred) if pred else None,
            "missed": sorted("→".join(x) for x in truth - pred), "extra": sorted("→".join(x) for x in pred - truth)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--synth-yaml", required=True)
    ap.add_argument("--manifest-json", required=True)
    ap.add_argument("--ob-yaml", required=True)
    ap.add_argument("--trial-dir", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    docs = [d for f in (a.ob_yaml, a.synth_yaml) for d in yaml.safe_load_all(open(f, encoding="utf-8")) if d]
    manifest = json.load(open(a.manifest_json))
    owner = {s["name"]: t["trial_id"] for t in manifest for s in t["services"]}
    truth = defaultdict(set)
    for t in manifest:
        for e in t["edges"]:
            if e["in_config"]:
                truth[t["trial_id"]].add((e["source"], e["destination"]))

    llm = defaultdict(set)
    quotes_ok = quotes_bad = 0
    _, envs = build_reader(docs, True)
    for f in sorted(glob.glob(os.path.join(a.trial_dir, "trial-*.json"))):
        d = json.load(open(f))
        for e in d["config_evidence"]:
            if e["config_finding"].startswith("FOUND") and e.get("destination_canonical_service"):
                llm[d["trial_id"]].add((e["source_canonical_service"], e["destination_canonical_service"]))
            for r in e.get("evidence_refs") or []:
                val = envs.get(e["source_canonical_service"], {}).get(r.get("key"))
                if val is not None and (r.get("quote") or "") in val:
                    quotes_ok += 1
                else:
                    quotes_bad += 1

    out = {"note": "LLM = config_evidence đã thu trên cụm Oracle (gpt-4o-mini); regex = baseline v1 chạy offline trên manifest dựng lại",
           "manifest_check": {"quotes_matched": quotes_ok, "quotes_mismatched": quotes_bad},
           "truth_pairs": sum(len(v) for v in truth.values()), "modes": {}}
    trials = sorted(truth)
    for mode, fill in (("nguyen_trang", False), ("bu_nhan", True)):
        reader, _ = build_reader(docs, fill)
        recs = rb.collect_config_evidence(reader, "offline", namespaces=[NS])
        pred, pred_res = defaultdict(set), defaultdict(set)
        unowned, findings = 0, defaultdict(int)
        for r in recs:
            findings[str(r.config_finding.value if hasattr(r.config_finding, "value") else r.config_finding)] += 1
            t = owner.get(r.source_canonical_service)
            if t is None:
                unowned += 1                       # nguồn là Online Boutique — ngoài nhãn của đợt dữ liệu
                continue
            f = str(getattr(r.config_finding, "value", r.config_finding))
            if f.startswith("FOUND"):
                pred[t].add((r.source_canonical_service, r.destination_canonical_service))
            if f.startswith("FOUND") and f != "FOUND_UNRESOLVED":
                pred_res[t].add((r.source_canonical_service, r.destination_canonical_service))
        out["modes"][mode] = {"records": len(recs), "records_from_ob_sources": unowned, "findings": dict(findings),
                              "per_trial": {t: prf(pred[t], truth[t]) for t in trials},
                              "total": prf(set().union(*[{(t,) + p for p in pred[t]} for t in trials]),
                                           set().union(*[{(t,) + p for p in truth[t]} for t in trials])),
                              # chỉ kết quả đã khớp Service thật (bỏ FOUND_UNRESOLVED: "python", "trial-01"...)
                              "total_resolved_only": prf(set().union(*[{(t,) + p for p in pred_res[t]} for t in trials]),
                                                         set().union(*[{(t,) + p for p in truth[t]} for t in trials]))}
    out["llm"] = {"per_trial": {t: prf(llm[t], truth[t]) for t in trials},
                  "total": prf(set().union(*[{(t,) + p for p in llm[t]} for t in trials]),
                               set().union(*[{(t,) + p for p in truth[t]} for t in trials]))}
    # Wilcoxon signed-rank trên 15 cặp recall / precision (CONFIG_EVIDENCE_COLLECTOR.md mục 9.2)
    try:
        from scipy.stats import wilcoxon
        for metric in ("recall", "precision"):
            x = [out["llm"]["per_trial"][t][metric] or 0.0 for t in trials]
            y = [out["modes"]["bu_nhan"]["per_trial"][t][metric] or 0.0 for t in trials]
            diffs = [i - j for i, j in zip(x, y)]
            out.setdefault("wilcoxon_llm_vs_regex_bu_nhan", {})[metric] = (
                {"p": None, "note": "15 cặp bằng nhau hoàn toàn — không có khác biệt để kiểm định"}
                if not any(diffs) else {"p": float(wilcoxon(x, y).pvalue)})
    except ImportError:
        out["wilcoxon_llm_vs_regex_bu_nhan"] = "scipy chưa cài"
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, block in (("LLM", out["llm"]), ("regex nguyên trạng", out["modes"]["nguyen_trang"]),
                        ("regex bù nhãn", out["modes"]["bu_nhan"])):
        t = block["total"]
        if "total_resolved_only" in block:
            u = block["total_resolved_only"]
            print(f"{name + ' (đã khớp)':20s} TP {u['tp']:3d}  FP {u['fp']:3d}  FN {u['fn']:3d}  recall {u['recall']}  precision {u['precision']}")
        print(f"{name:20s} TP {t['tp']:3d}  FP {t['fp']:3d}  FN {t['fn']:3d}  recall {t['recall']}  precision {t['precision']}")
    print("kiểm manifest:", out["manifest_check"], "| wilcoxon:", out.get("wilcoxon_llm_vs_regex_bu_nhan"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
