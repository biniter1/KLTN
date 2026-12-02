#!/usr/bin/env bash
# Chạy `terraform apply` lặp lại tới khi tạo được VM A1 (hết capacity là bình thường).
# Mỗi lần thất bại vì "Out of ... capacity" -> đổi AD (nếu region có nhiều AD), chờ 60 giây.
# Lỗi KHÁC (sai OCID, sai key, hết hạn mức...) -> dừng ngay để sửa.
# Dùng: ./apply_retry.sh            (Ctrl+C để dừng)
set -uo pipefail
cd "$(dirname "$0")"
TF="${TF:-terraform}"
$TF init -input=false >/dev/null || exit 1
i=0
while true; do
  out=$($TF apply -auto-approve -input=false -var "ad_index=$i" 2>&1)
  rc=$?
  if [ $rc -eq 0 ]; then
    echo "$out" | tail -n 8
    echo "=> TẠO ĐƯỢC MÁY. Lệnh SSH: $($TF output -raw ssh_command)"
    exit 0
  fi
  if echo "$out" | grep -qiE "out of (host )?capacity"; then
    echo "$(date '+%F %H:%M:%S') hết capacity (ad_index=$i), thử lại sau 60s..."
    i=$((i + 1)); sleep "${RETRY_SECONDS:-60}"
  else
    echo "$out" | tail -n 25
    echo "=> LỖI KHÁC capacity — dừng. Sửa theo thông báo trên rồi chạy lại."
    exit 1
  fi
done
