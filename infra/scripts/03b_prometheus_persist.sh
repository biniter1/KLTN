#!/usr/bin/env bash
# 02/12 (đợt dữ liệu mới): Prometheus addon của Istio mặc định lưu dữ liệu ở emptyDir -> pod
# bị tạo lại (OOM, node restart, VM reboot) là MẤT cả tuần dữ liệu. Script này:
#   1) đổi volume dữ liệu sang hostPath /data/prometheus (= /var/lib/kltn/prometheus trên VM,
#      qua extraMounts của worker đầu trong kind-cluster-config.yaml) + ghim pod vào node đó;
#   2) đặt retention 30 ngày (mặc định addon ngắn hơn cửa sổ chạy lại);
#   3) (tuỳ chọn --install-cron) cài cron sao lưu thư mục dữ liệu mỗi ngày, giữ 3 bản.
# Chạy SAU 03_install_istio.sh. Idempotent.
set -euo pipefail
export PATH="$HOME/bin:$PATH"
CLUSTER_NAME="${CLUSTER_NAME:-kltn-eval}"
NODE="${PROM_NODE:-${CLUSTER_NAME}-worker}"

kubectl -n istio-system get deploy prometheus -o json | python3 -c '
import json, sys
node = sys.argv[1]
d = json.load(sys.stdin)
spec = d["spec"]["template"]["spec"]
spec["nodeSelector"] = {"kubernetes.io/hostname": node}
for v in spec["volumes"]:
    if v["name"] == "storage-volume":
        v.pop("emptyDir", None)
        v["hostPath"] = {"path": "/data/prometheus", "type": "DirectoryOrCreate"}
for c in spec["containers"]:
    if c["name"] == "prometheus-server":
        args = [a for a in c.get("args", []) if not a.startswith("--storage.tsdb.retention.time")]
        c["args"] = args + ["--storage.tsdb.retention.time=30d"]
for k in ("status",):
    d.pop(k, None)
d["metadata"] = {"name": d["metadata"]["name"], "namespace": d["metadata"]["namespace"],
                 "labels": d["metadata"].get("labels", {})}
json.dump(d, sys.stdout)
' "$NODE" | kubectl apply -f -
kubectl -n istio-system rollout status deploy/prometheus --timeout=300s
echo "Prometheus: dữ liệu ở /var/lib/kltn/prometheus trên VM, retention 30d, node $NODE"

if [ "${1:-}" = "--install-cron" ]; then
  CRON_LINE='17 3 * * * tar -C /var/lib/kltn -czf /var/lib/kltn/backup/prometheus-$(date -u +\%F).tgz prometheus && ls -1t /var/lib/kltn/backup/prometheus-*.tgz | tail -n +4 | xargs -r rm -f'
  sudo mkdir -p /var/lib/kltn/backup
  # `crontab -l` trả 1 khi chưa có crontab -> phải `|| true`, nếu không set -e/pipefail làm
  # script thoát im lặng (lỗi thật gặp trên VM 10/12).
  { sudo crontab -l 2>/dev/null | grep -v 'kltn/backup/prometheus' || true; echo "$CRON_LINE"; } | sudo crontab -
  echo "Đã cài cron sao lưu 03:17 UTC hằng ngày -> /var/lib/kltn/backup (giữ 3 bản)."
fi
