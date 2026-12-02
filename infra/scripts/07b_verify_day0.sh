#!/usr/bin/env bash
# 02/12 — Kiểm "ngày 0" cho đợt dữ liệu mới (DOT_DU_LIEU_MOI.md mục 4) TRƯỚC khi tính cửa sổ
# 7 ngày. Chạy sau 05_deploy_synth.sh khoảng 15 phút (cần có lưu lượng để đo).
# Chỉ báo cáo, không sửa gì. Exit 1 nếu có mục FAIL.
# Dùng: ./07b_verify_day0.sh [namespace]
set -uo pipefail
export PATH="$HOME/bin:$PATH"
NS="${1:-shared-eval}"
INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFEST="$INFRA_DIR/synth_meta/manifest.json"
FAIL=0
ok()   { echo "  [OK]   $*"; }
bad()  { echo "  [FAIL] $*"; FAIL=1; }
warn() { echo "  [WARN] $*"; }

echo "=== 1. Tài nguyên ==="
PENDING=$(kubectl get pods -A --field-selector=status.phase=Pending --no-headers 2>/dev/null | wc -l)
[ "$PENDING" -eq 0 ] && ok "không có pod Pending" || { bad "$PENDING pod Pending:"; kubectl get pods -A --field-selector=status.phase=Pending; }
NOTREADY=$(kubectl get pods -n "$NS" --no-headers | awk '{split($2,a,"/"); if (a[1]!=a[2]) print}' | wc -l)
[ "$NOTREADY" -eq 0 ] && ok "mọi pod trong $NS Ready" || bad "$NOTREADY pod trong $NS chưa Ready"
FREE_GB=$(df -BG --output=avail / | tail -1 | tr -dc '0-9')
[ "$FREE_GB" -ge 50 ] && ok "đĩa còn ${FREE_GB}G" || bad "đĩa chỉ còn ${FREE_GB}G (< 50G)"
W=$(sysctl -n fs.inotify.max_user_watches); I=$(sysctl -n fs.inotify.max_user_instances)
[ "$W" -ge 524288 ] && [ "$I" -ge 512 ] && ok "inotify watches=$W instances=$I" || \
  bad "inotify thấp (watches=$W instances=$I) -> sudo sysctl fs.inotify.max_user_watches=524288 fs.inotify.max_user_instances=512"
free -g | awk '/Mem:/{print "  [INFO] RAM dùng " $3 "G / " $2 "G"}'

echo "=== 2. Mesh ==="
kubectl get deploy waypoint -n "$NS" >/dev/null 2>&1 && ok "waypoint có trong $NS" || bad "thiếu waypoint trong $NS"
crontab -l 2>/dev/null | grep -q 'kltn/backup/prometheus' || sudo crontab -l 2>/dev/null | grep -q 'kltn/backup/prometheus' \
  && ok "cron sao lưu Prometheus đã cài" || warn "chưa cài cron sao lưu (03b_prometheus_persist.sh --install-cron)"

echo "=== 3. Truy vấn Prometheus (port-forward tạm) ==="
kubectl -n istio-system port-forward svc/prometheus 19090:9090 >/dev/null 2>&1 &
PF=$!; trap 'kill $PF 2>/dev/null' EXIT; sleep 4
python3 - "$NS" "$MANIFEST" <<'PY'
import json, sys, urllib.parse, urllib.request
ns, manifest_path = sys.argv[1], sys.argv[2]
def q(expr):
    url = "http://127.0.0.1:19090/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    return json.load(urllib.request.urlopen(url, timeout=20))["data"]["result"]
def val(r): return sum(float(x["value"][1]) for x in r)
fail = False
def report(cond, msg):
    global fail
    print(("  [OK]   " if cond else "  [FAIL] ") + msg); fail |= not cond

# a) nhãn request_path có mặt (N1 cần path /healthz)
r = q(f'count(istio_requests_total{{destination_workload_namespace="{ns}",reporter="waypoint",request_path!=""}})')
report(val(r) > 0, "nhãn request_path có trên istio_requests_total")
# b) TCP: byte của kết nối sống lâu (cartservice -> redis-cart) và kết nối mới tới kho cấy
r = q(f'sum(increase(istio_tcp_sent_bytes_total{{destination_workload_namespace="{ns}",reporter="waypoint",'
      f'source_canonical_service="cartservice",destination_canonical_service="redis-cart"}}[10m]))')
report(val(r) > 0, f"byte TCP cartservice->redis-cart trong 10 phút = {val(r):.0f}")
for store in ("redis-store", "postgres-store"):
    r = q(f'sum(increase(istio_tcp_connections_opened_total{{reporter="waypoint",destination_canonical_service="{store}"}}[10m]))')
    print(("  [OK]   " if val(r) > 0 else "  [WARN] ") + f"kết nối TCP mới tới {store} trong 10 phút = {val(r):.0f}"
          + ("" if val(r) > 0 else " (bình thường nếu trial chưa có cạnh A2 tới kho này)"))
# c) tỉ lệ lỗi theo service cấy nguồn (1 giờ qua)
manifest = json.load(open(manifest_path))
names = sorted(s["name"] for t in manifest for s in t["services"])
regex = "|".join(names)
tot = q(f'sum by (source_canonical_service)(increase(istio_requests_total{{reporter="waypoint",source_canonical_service=~"{regex}"}}[1h]))')
err = q(f'sum by (source_canonical_service)(increase(istio_requests_total{{reporter="waypoint",source_canonical_service=~"{regex}",'
        f'response_code=~"5..|0"}}[1h])) or sum by (source_canonical_service)(increase(istio_requests_total{{reporter="waypoint",'
        f'source_canonical_service=~"{regex}",grpc_response_status!~"0|"}}[1h]))')
errs = {x["metric"]["source_canonical_service"]: float(x["value"][1]) for x in err}
seen = 0
for x in tot:
    s, t = x["metric"]["source_canonical_service"], float(x["value"][1])
    if t <= 0: continue
    seen += 1
    ratio = errs.get(s, 0.0) / t
    if ratio >= 0.05: report(False, f"{s}: lỗi {ratio:.0%} trên {t:.0f} request")
report(seen > 0, f"{seen} service cấy có lưu lượng HTTP/gRPC trong 1 giờ qua (lỗi < 5% nếu không có dòng FAIL ở trên)")
# d) lịch theo UTC
from datetime import datetime, timezone
start = min(d for t in manifest for e in t["edges"] for d in e["active_dates"])
print(f"  [INFO] giờ UTC hiện tại {datetime.now(timezone.utc):%Y-%m-%d %H:%M}; ngày đầu cửa sổ trong lịch: {start} "
      f"(export dùng --end-time <ngày đầu + 6>T23:59:59Z)")
sys.exit(1 if fail else 0)
PY
[ $? -eq 0 ] || FAIL=1
echo ""
[ "$FAIL" -eq 0 ] && echo "=> NGÀY 0 ĐẠT. Có thể bắt đầu tính cửa sổ 7 ngày." || echo "=> CÒN MỤC FAIL — sửa trước khi tính cửa sổ."
exit $FAIL
