#!/usr/bin/env bash
# Bật Audit Log cho kube-apiserver của cụm kind bằng cách sửa static pod trong node.
# Làm sau khi tạo cụm (không dùng kubeadmConfigPatches để khỏi phụ thuộc phiên bản kubeadm).
# kubelet tự khởi động lại kube-apiserver; mất ~30–60 giây.
set -euo pipefail
CLUSTER="${1:-kltn-zt}"
NODE="${CLUSTER}-control-plane"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
M=/etc/kubernetes/manifests/kube-apiserver.yaml

docker exec "$NODE" mkdir -p /etc/kubernetes/policies /var/log/kubernetes
docker cp "$HERE/audit-policy.yaml" "$NODE:/etc/kubernetes/policies/audit-policy.yaml"
if docker exec "$NODE" grep -q -- "--audit-policy-file" "$M"; then
  echo "Audit Log đã bật từ trước."; exit 0
fi
docker exec "$NODE" cp "$M" /root/kube-apiserver.yaml.bak      # bản lưu NGOÀI thư mục manifests
docker exec "$NODE" sed -i \
  -e 's#^    - kube-apiserver$#    - kube-apiserver\n    - --audit-policy-file=/etc/kubernetes/policies/audit-policy.yaml\n    - --audit-log-path=/var/log/kubernetes/audit.log\n    - --audit-log-maxsize=50\n    - --audit-log-maxbackup=2#' \
  -e 's#^    volumeMounts:$#    volumeMounts:\n    - mountPath: /etc/kubernetes/policies\n      name: audit-policies\n      readOnly: true\n    - mountPath: /var/log/kubernetes\n      name: audit-logs#' \
  -e 's#^  volumes:$#  volumes:\n  - hostPath:\n      path: /etc/kubernetes/policies\n      type: DirectoryOrCreate\n    name: audit-policies\n  - hostPath:\n      path: /var/log/kubernetes\n      type: DirectoryOrCreate\n    name: audit-logs#' \
  "$M"
echo "Đã sửa $M. Chờ kube-apiserver khởi động lại..."
for i in $(seq 1 40); do
  sleep 5
  if kubectl --context "kind-$CLUSTER" get --raw /readyz >/dev/null 2>&1; then
    echo "kube-apiserver sẵn sàng."; exit 0
  fi
done
echo "kube-apiserver chưa lên sau 200 giây. Khôi phục: docker exec $NODE cp /root/kube-apiserver.yaml.bak $M"
exit 1
