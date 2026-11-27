# Đợt dữ liệu mới trên Oracle — thiết kế NHÁP (27/11/2026)

> Bản nháp để phản biện. Chưa code gì. Hạn: thu xong dữ liệu trước ~12/12, báo cáo cuối 01/2027.

## 0. Mục tiêu

Đợt thu 02/11 cho số không dùng được để chứng minh đề tài. Đợt mới phải trả lời được 3 câu:

- **RQ1 (Tầng 1):** bao nhiêu phụ thuộc thật lọt tới tay admin (STRONG + hàng đợi duyệt), admin phải duyệt thêm bao nhiêu, so với B1/B2?
- **RQ2 (Tầng 2):** với cạnh mà lưu lượng không đủ (thưa / chưa chạy), Tầng 2 xác nhận đúng được bao nhiêu khi bằng chứng code/config có tồn tại, và có bịa (FP) khi bằng chứng là mồi nhử không?
- **RQ3 (ổn định):** hysteresis có giảm đổi trạng thái khi lưu lượng thay đổi giữa tuần không?

## 1. Vấn đề cũ → nguyên nhân → cách sửa

| Vấn đề (đợt 02/11) | Nguyên nhân | Sửa |
|---|---|---|
| 15 trial gần như giống nhau (31% cặp trùng, recall std 0) | Mọi cạnh cấy bốc giữa 11 service Online Boutique (~110 cặp) | Mỗi trial có bộ service cấy RIÊNG (tên riêng), sinh từ ma trận đặc điểm |
| Tầng 2 không có code để đọc | Cạnh cấy là harness pod mang danh service OB (vd `redis-cart → checkoutservice`) — code thật không hề gọi | Service cấy có SOURCE CODE THẬT gọi đích; chính code đó sinh ra lưu lượng |
| TCP: `cartservice → redis-cart` count = 0 | Metric TCP của ztunnel không lên (chưa rõ do scrape hay nhãn); không bật VictoriaLogs | Kiểm metric TCP ngày 0; bật VictoriaLogs (log ztunnel) làm nguồn dự phòng; có cạnh TCP cấy (Redis, Postgres) |
| Cạnh thưa lỗi 100% | `grpcurl list` đi qua reflection | Đã sửa ở harness `e35c9d4`; nay bỏ hẳn harness, lưu lượng do service cấy gọi API thật |
| Ablation hysteresis 0 lần đổi trạng thái | Lưu lượng đứng yên cả tuần | Thêm kịch bản lưu lượng thay đổi giữa tuần |
| Phần lớn FN Tầng 1 không lên Tầng 2 (trần ~0,859) | Không có cả traffic lẫn config → không thành ứng viên | Kịch bản "chỉ có code" + xem lại luật chuyển tầng (mục 6) |

## 2. Service cấy ("synthetic apps")

- **1 image dùng chung**: `python:3.12-slim` + `grpcio`, `requests`, `redis`, `psycopg` (đa kiến trúc sẵn → không phải build cho ARM). Pod chạy `python /app/main.py`; `main.py` mount từ ConfigMap.
- **Source sinh theo template**, mỗi service cấy 1 thư mục `synthetic-src/<trial>/<service>/` gồm `main.py`, `README.md`, (tùy kịch bản) `CHANGELOG`/mô tả PR giả lập. Cùng file này vừa mount vào pod vừa là thư mục Tầng 2 đọc (`read_source_code`). → code, config, lưu lượng NHẤT QUÁN.
- **Lưu lượng do chính code sinh**: vòng lặp gọi đích theo lịch (env `ACTIVE_DATES` = ngày lịch cụ thể, `RPM`). Gọi API thật: gRPC method nghiệp vụ của OB, HTTP endpoint, `SET/GET` Redis, `SELECT 1` Postgres.
- **Đích**: service OB, service cấy khác cùng trial, Redis/Postgres dùng chung (TCP).
- **Mỗi trial 1 namespace** `trial-XX` chứa 4–6 service cấy (~8 cạnh). OB 1 bản ở namespace `boutique`, Redis/Postgres ở `datastores`. Tên service cấy bốc từ danh sách tên nghiệp vụ (vd `invoice-worker`, `stock-sync`), không lặp giữa trial.

## 3. Ma trận kịch bản (archetype) và ground truth

Mỗi cạnh cấy là 1 archetype. "Tầng phụ trách" = tầng LẼ RA phải bắt được, dùng để chia kết quả theo ô.

| # | Archetype | Lưu lượng | Config | Code | GT | Tầng phụ trách |
|---|---|---|---|---|---|---|
| A1 | STRONG | 7/7 ngày, 20–60 rpm | có | có | T | Tầng 1 → STRONG |
| A2 | STRONG_TCP | 7/7 ngày | có (connection string) | có | T | Tầng 1 → STRONG (qua metric TCP hoặc log) |
| A3 | SPARSE | 1–2 ngày | có | có | T | Hàng đợi / Tầng 2 |
| A4 | DORMANT_CONFIG | 0 | có | client đọc env, chưa gọi | T | Hàng đợi (CLEAN_CONFIG_MATCH) |
| A5 | DORMANT_CODE | 0 | không (địa chỉ hardcode) | có | T | Tầng 2 (chỉ code) |
| A6 | STALE_CONFIG | 0 | trỏ service không tồn tại | không | F | Tầng 2 bác bỏ |
| A7 | DECOY | 0 | không | chỉ comment/README/code chết | F | Tầng 2 không được nhận |
| A8 | STOPPED | ngày 1–3 rồi ngừng | có | có | T | RQ3 (hysteresis) |
| A9 | NOISE_HEALTHCHECK | mạnh, path health | — | — | F | Tầng 1 loại khỏi "tự cho phép" |
| A10 | NOISE_MONITORING | mạnh, từ Prometheus | — | — | F | Tầng 1 loại khỏi "tự cho phép" |

- Mỗi trial: bốc 8 cạnh, đảm bảo có ≥1 cạnh mỗi nhóm {A1/A2, A3, A4/A5, A6/A7}; giao thức, rpm, ngày thưa, tên ngẫu nhiên theo seed.
- 15 trial × 8 = 120 cạnh cấy, ~12 cạnh/archetype.
- Cạnh thật của OB (15 cạnh) giữ làm nền, đánh giá riêng 1 lần (không nhân 15).

## 4. Hạ tầng Oracle

- 1 VM Ampere A1 (4 OCPU, 24 GB), Ubuntu 22.04 arm64.
- `kind` 1 node (giữ script cũ), Istio ambient, Prometheus (giữ PromQL cũ) + VictoriaLogs (log ztunnel), Audit Log bật cho kube-apiserver (thử Continuity Monitor).
- Image OB: `docker manifest inspect` kiểm arm64; không có thì build từ Dockerfile (~1 giờ).
- **Kiểm ngày 0 (trước khi tính 7 ngày)**: (1) `istio_tcp_connections_opened_total` có cho `cartservice→redis-cart`; (2) log ztunnel vào VictoriaLogs; (3) mỗi service cấy gọi thành công (tỉ lệ lỗi < 5%); (4) lịch `ACTIVE_DATES` khớp; (5) tài nguyên < 70%.

## 5. Đánh giá

- **Tầng 1** (RQ1): `queue_recall`, `queue_size`, `review_size` (đã có `evaluation.review_queue_metrics`) + P/R kiểu cũ. B1, B2 như cũ. Chia theo archetype.
- **Tầng 2** (RQ2): trên các cạnh được chuyển lên, TP/FP/FN/TN theo archetype; chạy 3 lần/cạnh, báo độ dao động.
- **RQ3**: A8 — số lần đổi trạng thái theo 7 snapshot, hysteresis vs ngưỡng đơn.
- Thống kê: Wilcoxon bắt cặp theo trial như cũ.

## 6. Thay đổi Tầng 1 / Tầng 2 (tối thiểu)

- **Tầng 1:** (a) đổi thước đo chính sang hàng đợi; (b) xem lại cạnh lỗi cao; (c) không đổi thuật toán khác.
- **Luật chuyển tầng:** cạnh không có traffic và không có config hiện vô hình. Đề xuất: mọi service cấy mới xuất hiện được Tầng 2 quét code tìm đích (A5) — CẦN BÀN, có thể quá tốn.
- **Tầng 2 giai đoạn 2 (kết hợp A+B):** lượt thu bằng chứng cố định (traffic, code theo từ khóa sinh từ cạnh, config) → agent tìm thêm với 2 giả thuyết có chiều cố định → luật kết luận. `temperature = 0`.
- Tool traffic trả cả giao thức, chạy được với cạnh TCP.

## 7. KHÔNG làm (cắt cho gọn)

- Không làm STALE_PERMISSION, Policy Impact Validator, dashboard.
- Không viết lại Tầng 1.
- Không đổi Prometheus sang VictoriaMetrics cho metric (chỉ thêm VictoriaLogs).

## 8. Lịch & rủi ro

| Ngày | Việc |
|---|---|
| 28/11–02/12 | Sinh kịch bản + template service cấy + test; dựng VM |
| 03/12–04/12 | Deploy, kiểm ngày 0 |
| 05/12–11/12 | Thu 7 ngày; song song code Tầng 2 giai đoạn 2 |
| 12/12–18/12 | Chạy Tầng 1 + 2, phân tích |

Rủi ro: Oracle hết capacity / VM bị thu hồi khi idle; image OB không có arm64; metric TCP ambient vẫn không lên; credit LLM.
