# Cụm demo Continuity Monitor (`kltn-zt`)

Cụm kind thứ hai, 1 node, trên cùng VM Oracle. Không đụng cụm `kltn-eval`, Prometheus hay
dữ liệu shared-eval. Dùng Cilium (thay vì Calico) vì Calico bản mã nguồn mở không có flow
log; Hubble của Cilium ghi được kết nối bị NetworkPolicy chặn, đúng định dạng
`continuity/blocked.py` đọc (`--blocked-format cilium`).

Ba kịch bản cho buổi bảo vệ, khớp báo cáo mục 3.10.4–3.10.5:

| Kịch bản | Làm gì | Hệ thống thấy gì |
|---|---|---|
| 1. Kết nối bị chặn | thêm service `report` gọi `db` (chưa có trong chính sách) | `BLOCKED_CONNECTION` → admin mở ngoại lệ khẩn cấp trên dashboard, áp YAML, kết nối thông |
| 2. Sửa tay ngoài quy trình | `kubectl apply` một policy mở `db` cho mọi pod | `UNATTRIBUTED_CONFIG_CHANGE` (không phải GitOps, không thuộc ngoại lệ nào) |
| 3. Ngoại lệ quá hạn | ngoại lệ ở kịch bản 1 đặt hạn ngắn | `EMERGENCY_EXCEPTION_EXPIRED`, không tự gỡ, chờ người quyết |

Mọi lệnh chạy trên VM (`ssh -i ~/.ssh/kltn_oracle ubuntu@149.118.57.126`), mỗi lần một lệnh,
xem kết quả rồi mới sang lệnh sau. Không cần reboot VM.

## 0. Kiểm tra trước

```bash
free -h && kind get clusters
```
Cần còn trống ≥ 3 GB RAM. `kind get clusters` phải thấy `kltn-eval` (giữ nguyên).

```bash
cd ~/kltn-repo && git fetch origin && git checkout tier2-run-tooling && git pull --ff-only
```

Hai cụm kind trên một máy hay vướng giới hạn inotify (pod kẹt `CrashLoopBackOff` với lỗi
"too many open files"). Tăng tạm, không cần reboot:
```bash
sudo sysctl fs.inotify.max_user_instances=1024 fs.inotify.max_user_watches=1048576
```

## 1. Tạo cụm, cài Cilium, bật Audit Log

```bash
cd ~/kltn-repo/infra/demo_zt && kind create cluster --name kltn-zt --config kind-zt.yaml
```
Node sẽ `NotReady` cho tới khi có CNI, như thế là đúng.

Cài Cilium CLI (arm64) nếu chưa có:
```bash
command -v cilium || (curl -fsSL -o /tmp/cilium.tgz https://github.com/cilium/cilium-cli/releases/latest/download/cilium-linux-arm64.tar.gz && sudo tar -C /usr/local/bin -xzf /tmp/cilium.tgz cilium)
```

```bash
cilium install --context kind-kltn-zt --set hubble.enabled=true && cilium status --context kind-kltn-zt --wait
```

```bash
./enable_audit.sh kltn-zt
```
In "kube-apiserver sẵn sàng." là xong. Lỗi thì script in lệnh khôi phục.

**Từ đây mọi `kubectl` dùng `--context kind-kltn-zt`** (context mặc định có thể đang là cụm
khác; đừng đổi để khỏi nhầm sang `kltn-eval`).

## 2. Ứng dụng demo và chính sách đã duyệt

```bash
kubectl --context kind-kltn-zt apply -f app.yaml && kubectl --context kind-kltn-zt -n zt-demo rollout status deploy/web deploy/api deploy/db
```

```bash
kubectl --context kind-kltn-zt apply -f policies.yaml
```

Kiểm tra quan hệ thật vẫn chạy (phải thấy `200`):
```bash
kubectl --context kind-kltn-zt -n zt-demo logs deploy/web -c caller --tail 3 && kubectl --context kind-kltn-zt -n zt-demo logs deploy/api -c caller --tail 3
```

(Tuỳ chọn, minh hoạ Policy Impact Validator trên cụm thật.) Lưu danh sách pod để kiểm một
chính sách viết tay:
```bash
kubectl --context kind-kltn-zt get pods -n zt-demo -o json > ~/zt-demo/pods.json
```

## 3. API Server cho cụm demo (DB riêng)

```bash
mkdir -p ~/zt-demo && cd ~/kltn-repo/orchestration && nohup python3 -m orchestration.cli_api --db ~/zt-demo/zt.sqlite3 --port 8090 --no-github > ~/zt-demo/api.log 2>&1 &
```

Trên WSL, mở đường hầm rồi vào `http://localhost:8090/ui/` bằng trình duyệt:
```bash
ssh -i ~/.ssh/kltn_oracle -N -L 8090:localhost:8090 ubuntu@149.118.57.126
```

Lượt quét đầu (lúc này 6 policy vừa áp sẽ hiện là thay đổi không rõ nguồn, vì chưa có GitOps;
quyết "Ghi nhận người chịu trách nhiệm" cho chúng trên dashboard để dọn hàng đợi):
```bash
~/kltn-repo/infra/demo_zt/sweep.sh
```

## 4. Kịch bản 1: kết nối bị chặn → ngoại lệ khẩn cấp

```bash
kubectl --context kind-kltn-zt apply -f ~/kltn-repo/infra/demo_zt/report-job.yaml
```
Chờ ~30 giây, log phải thấy `report->db 000` (bị chặn):
```bash
kubectl --context kind-kltn-zt -n zt-demo logs deploy/report --tail 3
```
```bash
~/kltn-repo/infra/demo_zt/sweep.sh
```
Dashboard → **Kết nối bị chặn** thấy `report → db TCP:8080`. Bấm **Mở ngoại lệ**, điền người
mở, phiếu, lý do, hạn **15 phút sau** (để có kịch bản 3), bấm Mở ngoại lệ. Lấy YAML và áp
(thay `<id>` bằng mã ngoại lệ, vd. `exc_001`):
```bash
curl -s localhost:8090/exceptions/<id>/policy | kubectl --context kind-kltn-zt apply -f -
```
Log `report` chuyển sang `200`. Trong **Hàng đợi duyệt**, việc `BLOCKED_CONNECTION` chọn
"Hợp lệ" và điền mã ngoại lệ. Quét lại: thay đổi tạo policy `zt-exc-…` được quy về ngoại lệ.

## 5. Kịch bản 2: sửa tay ngoài quy trình

```bash
kubectl --context kind-kltn-zt apply -f ~/kltn-repo/infra/demo_zt/handmade-open.yaml && ~/kltn-repo/infra/demo_zt/sweep.sh
```
Dashboard → **Thay đổi chính sách** thấy `NetworkPolicy/zt-demo/tmp-open-db`, actor là
`kubernetes-admin`, "không rõ nguồn". Hàng đợi có `UNATTRIBUTED_CONFIG_CHANGE`.
Nếu muốn, kiểm policy này bằng Validator (trang **Sinh và kiểm NetworkPolicy**, dán nội dung
`handmade-open.yaml` và nội dung `~/zt-demo/pods.json`): DB demo không có dữ liệu quan hệ nên
kết quả là "luật không có bằng chứng", đúng như mong đợi với một luật mở cho mọi nguồn.

## 6. Kịch bản 3: ngoại lệ quá hạn

Sau hạn đã đặt ở bước 4, tải lại dashboard: ngoại lệ chuyển **Quá hạn**, hàng đợi có
`EMERGENCY_EXCEPTION_EXPIRED` (Gia hạn / Thu hồi / Hợp thức hoá). Policy ngoại lệ **vẫn còn
trên cụm**: công cụ không tự gỡ. Thu hồi thật:
```bash
kubectl --context kind-kltn-zt -n zt-demo delete networkpolicy -l kltn.zt/exception-id && ~/kltn-repo/infra/demo_zt/sweep.sh
```

## Dọn dẹp

```bash
kind delete cluster --name kltn-zt
```
Chỉ xoá cụm demo. Không chạy `kind delete clusters --all`.
