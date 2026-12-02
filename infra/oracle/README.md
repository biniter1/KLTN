# VM Oracle ARM bằng Terraform

Tạo 1 VM **Ampere A1 (4 OCPU / 24 GB / 150 GB, Ubuntu 22.04 aarch64)** + mạng riêng (chỉ mở
cổng 22). Cloud-init cài sẵn docker, python3-yaml, git, jq và nâng giới hạn inotify cho kind.
Nằm trong hạn mức Always Free.

Đã kiểm: `tofu validate` + `fmt` với provider `oracle/oci` 6.20.0; `apply_retry.sh` thử với
terraform giả (hết capacity 2 lần rồi thành công; lỗi khác thì dừng).

## Chạy (trên WSL Ubuntu hoặc Linux/macOS)

1. **Cài Terraform** (một lần):
   ```bash
   sudo apt-get update && sudo apt-get install -y gnupg software-properties-common curl
   curl -fsSL https://apt.releases.hashicorp.com/gpg | sudo gpg --dearmor -o /usr/share/keyrings/hashicorp.gpg
   echo "deb [signed-by=/usr/share/keyrings/hashicorp.gpg] https://apt.releases.hashicorp.com $(lsb_release -cs) main" \
     | sudo tee /etc/apt/sources.list.d/hashicorp.list
   sudo apt-get update && sudo apt-get install -y terraform
   ```
2. **API key cho Terraform**: Console → ảnh đại diện góc phải → **My profile** → **API keys** →
   **Add API key** → *Generate API key pair* → **Download private key** → **Add**.
   Copy đoạn "Configuration file preview" vào `~/.oci/config`, sửa dòng `key_file=` trỏ tới
   file `.pem` vừa tải (vd `~/.oci/oci_api_key.pem`), rồi `chmod 600 ~/.oci/*`.
3. **Khóa SSH mới** (không dùng lại khóa Azure cũ):
   ```bash
   ssh-keygen -t ed25519 -f ~/.ssh/kltn_oracle -N ""
   ```
4. **Biến**: `cp terraform.tfvars.example terraform.tfvars`, điền `tenancy_ocid` (dòng
   `tenancy=` trong config preview) và `region` (dòng `region=`). Nên đặt `ssh_source_cidr`
   = IP nhà bạn + `/32` (`curl -s ifconfig.me`).
5. **Tạo** (tự thử lại mỗi 60 giây khi hết capacity, có thể mất vài giờ — nên chạy trong `tmux`):
   ```bash
   ./apply_retry.sh
   ```
6. **Vào máy**: lệnh in ra cuối cùng, dạng `ssh -i ~/.ssh/kltn_oracle ubuntu@<IP>`.
   Đợi ~3 phút cho cloud-init xong (`cloud-init status --wait`), rồi làm tiếp theo
   `infra/README.md` (bỏ qua bước apt/sysctl — cloud-init đã làm).

**Không commit / không gửi ai**: `~/.oci/*.pem`, `~/.ssh/kltn_oracle`, `terraform.tfvars`,
`*.tfstate` (đã có trong .gitignore).

Xóa toàn bộ khi xong việc: `terraform destroy`.
