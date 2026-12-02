#!/usr/bin/env bash
# Sinh source + ground truth + manifest, build image kltn-synth:1 và nạp vào kind.
# Dùng: ./build.sh <window_start YYYY-MM-DD> [kind_cluster_name]
#   window_start: ngày đầu cửa sổ 7 ngày đánh giá (UTC) — lịch thưa/lạc tính theo ngày này.
set -euo pipefail
WINDOW_START="${1:?Cần ngày đầu cửa sổ, vd ./build.sh 2026-12-08}"
CLUSTER="${2:-kltn-eval}"
OB_PROTO_URL="${OB_PROTO_URL:-https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/v0.10.2/protos/demo.proto}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

rm -rf build && mkdir -p build
python3 codegen.py --window-start "$WINDOW_START" --out build
curl -fsSL -o build/demo.proto "$OB_PROTO_URL"
docker build -t kltn-synth:1 .
kind load docker-image kltn-synth:1 --name "$CLUSTER"
# ground truth đợt mới -> infra/ground_truth_synth/ (giữ ground_truth/ cũ của đợt 02/11).
# manifest/owner_map để RIÊNG: 08_export --all coi mọi *.json trong thư mục GT là 1 trial.
rm -rf ../ground_truth_synth ../synth_meta && cp -r build/ground_truth ../ground_truth_synth
mkdir -p ../synth_meta && cp build/owner_map.json build/manifest.json ../synth_meta/
python3 render_synth.py --manifest build/manifest.json > build/synth.yaml
echo "Xong. Áp dụng: kubectl apply -f $DIR/build/synth.yaml"
