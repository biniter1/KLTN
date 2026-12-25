"""Sinh / kiểm NetworkPolicy từ dòng lệnh (dùng được làm bước CI gate).

  # sinh bộ YAML cho quan hệ đã được phép của trial-01, kèm Impact Report tự kiểm
  python -m orchestration.cli_policy generate --db kltn.sqlite3 --run-id trial-01 \\
      --inventory pods.json --out policies.yaml

  # kiểm 1 file NetworkPolicy viết tay (CI: verdict BLOCKED -> mã thoát 1)
  python -m orchestration.cli_policy check --db kltn.sqlite3 --inventory pods.json --policy np.yaml

Danh sách pod: `kubectl get pods -A -o json > pods.json` (cách khuyên dùng), hoặc manifest.
`--record` ghi report vào policy_impact_reports để dashboard thấy."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .db import connect, connect_readonly, ensure_schema
from .policy import service
from .policy.inventory import load_inventory
from .policy.store import insert_report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("generate", "check"))
    ap.add_argument("--db", required=True)
    ap.add_argument("--inventory", nargs="+", required=True)
    ap.add_argument("--namespace", default="default", help="namespace mặc định cho manifest/policy thiếu namespace")
    ap.add_argument("--run-id", help="1 trial; bỏ trống = gộp mọi trial")
    ap.add_argument("--ambient", action="store_true", help="cụm chạy Istio ambient (mở cổng HBONE 15008)")
    ap.add_argument("--policy", help="file NetworkPolicy cần kiểm (check)")
    ap.add_argument("--out", help="file YAML sinh ra (generate)")
    ap.add_argument("--report", help="ghi Impact Report JSON ra file")
    ap.add_argument("--record", action="store_true", help="lưu report vào DB")
    ap.add_argument("--by", default="cli")
    a = ap.parse_args(argv)
    inv = load_inventory(a.inventory, default_namespace=a.namespace)
    conn = connect_readonly(a.db)
    try:
        if a.action == "generate":
            text, report = service.generate(conn, inv, run_id=a.run_id, ambient=a.ambient)
            if a.out:
                Path(a.out).write_text(text, encoding="utf-8")
            else:
                print(text)
        else:
            if not a.policy:
                ap.error("check cần --policy")
            text = Path(a.policy).read_text(encoding="utf-8")
            report = service.check(conn, inv, text, run_id=a.run_id, ambient=a.ambient, default_namespace=a.namespace)
    finally:
        conn.close()
    if a.report:
        Path(a.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if a.record:
        w = connect(a.db)
        ensure_schema(w)
        rid = insert_report(w, requested_by=a.by, origin="GENERATED" if a.action == "generate" else "SUBMITTED",
                            run_id=a.run_id, ambient=a.ambient, inventory_source=inv.source,
                            inventory_digest=inv.digest, policy_yaml=text, report=report)
        w.close()
        print(f"report_id {rid}", file=sys.stderr)
    c = report["counts"]
    print(f"verdict {report['verdict']}: would_break {c['would_break']}, unsupported {c['unsupported_by_evidence']}, "
          f"covered {c['covered']}, needs_manual_selector {c['needs_manual_selector']}, "
          f"unverifiable {c['unverifiable']}", file=sys.stderr)
    return 1 if report["verdict"] == "BLOCKED" else 0


if __name__ == "__main__":
    sys.exit(main())
