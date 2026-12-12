#!/usr/bin/env bash
# 02/12 — Deploy đợt dữ liệu mới (docs/design/DOT_DU_LIEU_MOI.md): Online Boutique (ghim
# v0.10.2) + 90 service cấy của 15 trial + Redis/Postgres, tất cả trong 1 namespace dùng chung.
# Thay cho 05_deploy_shared.sh (harness cũ mang danh service OB). Idempotent.
#
# Dùng: ./05_deploy_synth.sh <window_start YYYY-MM-DD> [namespace]
#   window_start: ngày đầu cửa sổ 7 ngày (UTC). Lịch cạnh thưa/lạc tính theo ngày này, nên
#                 chọn ngày SAU khi kiểm ngày 0 xong (07b_verify_day0.sh).
# Biến môi trường tuỳ chọn:
#   OB_IMAGE_PREFIX  nếu image OB chính thức không có arm64 và đã tự build: thay
#                    "us-central1-docker.pkg.dev/google-samples/microservices-demo/" bằng tiền tố này.
set -euo pipefail
export PATH="$HOME/bin:$PATH"
WINDOW_START="${1:?Cần window_start, vd ./05_deploy_synth.sh 2026-12-08}"
NAMESPACE="${2:-shared-eval}"
CLUSTER_NAME="${CLUSTER_NAME:-kltn-eval}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INFRA_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
CACHE_DIR="$INFRA_DIR/.cache"; mkdir -p "$CACHE_DIR"
OB_URL="${ONLINE_BOUTIQUE_MANIFEST_URL:-https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/v0.10.2/release/kubernetes-manifests.yaml}"
OB_CACHE="$CACHE_DIR/online-boutique-v0.10.2.yaml"

echo "=== [1/6] Namespace '$NAMESPACE' (Istio ambient) ==="
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
kubectl label namespace "$NAMESPACE" istio.io/dataplane-mode=ambient --overwrite

echo "=== [2/6] Waypoint L7 (bắt buộc: query HTTP và TCP đều lọc reporter=waypoint) ==="
istioctl waypoint apply -n "$NAMESPACE" --enroll-namespace --wait

echo "=== [3/6] Online Boutique v0.10.2 ==="
[ -f "$OB_CACHE" ] || curl -fsSL "$OB_URL" -o "$OB_CACHE"
if [ -n "${OB_IMAGE_PREFIX:-}" ]; then
  sed "s#us-central1-docker.pkg.dev/google-samples/microservices-demo/#${OB_IMAGE_PREFIX}#g" "$OB_CACHE" \
    | kubectl apply -n "$NAMESPACE" -f -
else
  kubectl apply -n "$NAMESPACE" -f "$OB_CACHE"
fi

echo "=== [4/6] Sinh source + ground truth, build image kltn-synth:1, nạp vào kind ==="
"$INFRA_DIR/synthetic/build.sh" "$WINDOW_START" "$CLUSTER_NAME"

echo "=== [5/6] Áp service cấy + Redis/Postgres ==="
kubectl apply -f "$INFRA_DIR/synthetic/build/synth.yaml"

echo "=== [6/6] Hạ request của waypoint (đỡ Pending trên 4 OCPU) ==="
"$SCRIPT_DIR/05b_trim_waypoint_resources.sh" "$NAMESPACE" || true

echo ""
echo "=> Xong. Ground truth: $INFRA_DIR/ground_truth_synth/ · manifest: $INFRA_DIR/synth_meta/manifest.json"
echo "   Kiểm ngày 0 SAU ~15 phút: ./07b_verify_day0.sh $NAMESPACE"
echo "   Sau 7 ngày, xuất dữ liệu:"
echo "     python3 08_export_trial_data.py --shared --shared-namespace $NAMESPACE \\"
echo "       --synth-manifest $INFRA_DIR/synth_meta/manifest.json \\"
echo "       --ground-truth-dir $INFRA_DIR/ground_truth_synth --all --end-time <ngày cuối>T23:59:59Z"
