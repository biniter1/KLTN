#!/usr/bin/env bash
# 1 lượt quét Continuity Monitor: lấy Audit Log + kết nối bị Hubble ghi DROPPED, nạp vào DB demo.
set -euo pipefail
CLUSTER="${CLUSTER:-kltn-zt}"
DB="${DB:-$HOME/zt-demo/zt.sqlite3}"
REPO="${REPO:-$HOME/kltn-repo}"
OUT="$(dirname "$DB")"; mkdir -p "$OUT"
docker exec "${CLUSTER}-control-plane" cat /var/log/kubernetes/audit.log > "$OUT/audit.log"
kubectl --context "kind-$CLUSTER" -n kube-system exec ds/cilium -c cilium-agent -- \
  hubble observe --namespace zt-demo --verdict DROPPED --since 2h -o json > "$OUT/drops.json" || true
echo "audit: $(wc -l < "$OUT/audit.log") dòng, drop: $(wc -l < "$OUT/drops.json") dòng"
cd "$REPO/orchestration"
python3 -m orchestration.cli_continuity --db "$DB" --audit-log "$OUT/audit.log" \
  --blocked-log "$OUT/drops.json" --blocked-format cilium || true
