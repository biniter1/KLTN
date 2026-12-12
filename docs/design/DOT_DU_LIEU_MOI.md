# Đợt dữ liệu mới trên Oracle — thiết kế (v1, 27/11/2026)

> Bản nháp đã qua 3 vòng phản biện (tính hợp lệ thí nghiệm · hạ tầng · phương pháp Tầng 1/2) và được tối giản lại. Chưa code. Chờ Bin duyệt các điểm ở mục 9.
> Mốc: thu xong dữ liệu trước ~12/12, báo cáo cuối 01/2027.

## 0. Câu hỏi cần trả lời

- **RQ1 (Tầng 1):** so với B1/B2, Tầng 1 bỏ sót bao nhiêu phụ thuộc thật (không tới tay admin), tự cho phép nhầm bao nhiêu, và bắt admin duyệt bao nhiêu?
- **RQ2 (Tầng 2):** với một tập cạnh cố định đưa vào Tầng 2, nó xác nhận đúng bao nhiêu phụ thuộc thật khi có code, và có xác nhận nhầm mồi nhử không?
- ~~RQ3 hysteresis~~ — **cắt**. Phản biện cho thấy với snapshot cộng dồn (`ablation.py`), kể cả lưu lượng bật/tắt xen kẽ thì hysteresis và ngưỡng đơn chỉ lệch 1–2 lần đổi trạng thái. Báo cáo giữ kết quả 02/11 (0 lần đổi) và ghi giới hạn.

## 1. Vấn đề cũ → nguyên nhân → sửa

| Vấn đề (02/11) | Nguyên nhân | Sửa |
|---|---|---|
| 15 trial gần như giống nhau | Cạnh cấy bốc giữa 11 service OB (~110 cặp) | Mỗi trial 1 namespace, service cấy riêng tên riêng |
| Tầng 2 không có code để đọc | Cạnh cấy là harness pod mang danh service OB | Service cấy có source thật; chính code đó sinh lưu lượng |
| TCP `cartservice→redis-cart` count = 0 | (Suy luận, chưa kiểm trên cụm) cartservice giữ 1 kết nối Redis mở từ 01/10 → `increase(connections_opened[7d]) = 0`; log ztunnel chỉ ghi khi kết nối đóng | Thêm metric byte TCP (`istio_tcp_sent_bytes_total`, `istio_tcp_received_bytes_total`) làm tín hiệu hoạt động; kiểm ngày 0 |
| Cạnh thưa lỗi 100% | `grpcurl list` qua reflection | Bỏ harness; service cấy gọi API thật |
| Nhiễu bị chấm là "sai" dù thiết kế nói phải cho phép | GT gán nhiễu = F | GT 3 nhãn (mục 3) |
| Không có cạnh âm nào có lưu lượng | Chỉ có nhiễu | Thêm A7 lưu lượng lạc |
| Tầng 2 chỉ nhận ~1 FN/trial | Đường đi qua Tầng 1 không đưa cạnh lên | RQ2 đo trên **tập cạnh đưa thẳng vào** (mục 5) |

## 2. Service cấy

- **1 image `kltn-synth:1`**, build ngay trên VM ARM (tự ra arm64) rồi `kind load`. Base `python:3.12-slim` + `requests`, `grpcio`, `redis`, `psycopg`. Stub gRPC của OB (`demo_pb2*.py`) sinh 1 lần lúc build, đặt ở `/app/_ob_stubs/` — **ngoài** thư mục source của service cấy (để Tầng 2 không đọc nhầm stub).
- **Code đóng trong image, KHÔNG mount bằng ConfigMap.** Nếu mount, Config Collector đọc luôn code (`collect.py::_collect_configmap_file_items`) → cột "config" của ma trận sai. Ngoài đời code cũng nằm trong image.
- Source sinh theo template vào `synthetic/src/<trial>/<service>/`; cùng thư mục là nơi Tầng 2 đọc. **3 template khác kiểu viết** (hàm thẳng · lớp client · nạp config từ biến), tên biến env bốc ngẫu nhiên, tên service trung tính (vd `otter-api`, `lynx-worker`) để không đoán được đích qua tên.
- **Lịch chạy** (`ACTIVE_DATES` theo UTC, `RPM`) nằm trong file `schedule.json` khóa theo mã lời gọi mờ (`c1`, `c2`), không chứa tên đích → collector có đọc cũng không lộ nhãn.
- Mỗi service cấy: ServiceAccount riêng, nhãn `app`, nhãn `test-harness=true` (đồng hồ deploy của orchestrator đọc nhãn này). HTTP gọi không dùng session (mỗi lần 1 kết nối). Redis/Postgres mở kết nối mới mỗi lần gọi.
- Gọi giữa service cấy bằng HTTP; gọi OB bằng gRPC method nghiệp vụ; TCP tới Redis/Postgres (`redis-store`, `postgres-store`).
- **(Chốt khi code 02/12) Mọi thứ trong 1 namespace `shared-eval`** (OB + 90 service cấy + kho dữ liệu) thay vì namespace/trial: 1 waypoint thay cho 17, không phải sửa bộ lọc namespace của collector. Trial phân biệt bằng **service nguồn** (tên riêng mỗi trial); export dùng `--synth-manifest` để chia theo nguồn, cặp lạ từ nguồn của trial vẫn được giữ để gán nhãn tay.

## 3. Ground truth và thành phần mỗi trial

**3 nhãn:**
- **DEP** — trong source có lời gọi tới đích mà luồng chạy thật đi tới được (kể cả nhánh hiếm), bất kể trong cửa sổ có lưu lượng hay không.
- **ALLOW_NONDEP** — healthcheck / monitoring: cần cho phép nhưng không phải phụ thuộc nghiệp vụ. **Đánh giá riêng**, không vào P/R.
- **NONE** — còn lại.

P/R chỉ tính trên DEP vs NONE. Phạm vi 1 trial = cạnh có **nguồn** thuộc namespace của trial. Cặp quan sát được mà không có trong GT (vd tới kube-dns) được liệt kê và gán tay trước khi chấm, báo số lượng.

**Thành phần CỐ ĐỊNH mỗi trial (10 cạnh)** — mẫu số bằng nhau giữa trial; chỉ ngẫu nhiên hóa tên, giao thức đích, rpm, ngày:

| # | Archetype | Lưu lượng | Config (env) | Code | GT | Đường đi dự kiến |
|---|---|---|---|---|---|---|
| A1 | STRONG | 7/7 ngày, 20–60 rpm | có | gọi | DEP | Tầng 1 STRONG |
| A2 | STRONG_TCP | 7/7 ngày, Redis hoặc Postgres | connection string | gọi | DEP | Tầng 1 STRONG (metric byte TCP) |
| A3 ×2 | SPARSE | 1–2 ngày, ≤500 req | **không** (hardcode) | gọi | DEP | WEAK → Tầng 2 (ca chính RQ2) |
| A4 | DORMANT_CONFIG | 0 | có | gọi trong nhánh hiếm | DEP | Hàng đợi (CLEAN_CONFIG_MATCH) |
| A5 | DORMANT_CODE | 0 | không | gọi trong nhánh hiếm | DEP | **Vô hình với mọi phương pháp** — giới hạn, báo riêng |
| A6 | STALE | 0 | env trỏ service CÓ thật | lời gọi nằm trong `legacy/` không import + PR "removed call" | NONE | Hàng đợi (FP của config) |
| A7 | SPURIOUS | 1 ngày, vài request (gọi debug) | không | lời gọi trong `legacy/` | NONE | WEAK (B1 tự cho phép → FP) |
| N1 | NOISE_HEALTH | mạnh, `/healthz` qua Service | — | — | ALLOW_NONDEP | riêng |
| N2 | NOISE_MONITOR | mạnh, SA `prometheus` qua Service | — | — | ALLOW_NONDEP | riêng |

- Một nửa số cạnh DEP **không** có README nhắc tới đích (để README không thành nhãn).
- 15 trial → A3: 30 cạnh, các archetype khác 15 cạnh, nhiễu 30.
- 15 cạnh thật của OB đánh giá riêng 1 lần (nền), không nhân 15.

## 4. Hạ tầng Oracle

- VM Ampere A1 4 OCPU / 24 GB, Ubuntu 22.04 arm64. Ước RAM 11–14 GB.
- **kind 3 node (giữ config cũ)** — 1 node thì tổng CPU request vượt 4 → pod Pending. Request pod cấy 10m/64Mi, chạy `05b` hạ request waypoint.
- Istio ambient **ghim phiên bản**; waypoint cho mọi namespace có đích (kể cả `datastores`, vì query TCP lọc `reporter="waypoint"`).
- Prometheus retention 30d trên **hostPath** (không emptyDir) + cron xuất số theo ngày ra đĩa host.
- **Không** VictoriaLogs, **không** Audit Log (không phục vụ RQ nào; log ztunnel không cứu được TCP).
- `01_install_tools.sh`: đổi `amd64` → `arm64`.
- Image OB: kiểm `docker manifest inspect` **ngay 28/11**. Không có arm64 → build lại (hướng dẫn Arm phải sửa Dockerfile 4 service: cartservice, emailservice, recommendationservice, loadgenerator). **Kế hoạch B** chốt muộn nhất 01/12: VM x86 khác.
- Oracle: thu hồi máy idle xét CPU/mạng/RAM < 20% — tải này khó bị coi là idle; nâng Pay-As-You-Go thì không bị thu hồi và dễ có capacity (chưa kiểm lại trên trang Oracle).

**Kiểm ngày 0 (trước khi tính 7 ngày):**
1. Không pod Pending; `df` dư ≥ 50 GB; đã nâng `fs.inotify.max_user_watches/instances`.
2. Mọi namespace đích có waypoint; nhãn `request_path` có mặt (cho N1).
3. `increase(istio_tcp_sent_bytes_total{reporter="waypoint"}[10m]) > 0` cho `cartservice→redis-cart` và một cạnh A2.
4. Mỗi service cấy gọi thành công (lỗi < 5%).
5. `ACTIVE_DATES` hiểu theo UTC, khớp `--end-time ...T23:59:59Z`.
6. Chạy thử export 1 trial thấy cạnh tới `boutique` và `datastores`.
7. Cron backup Prometheus chạy được.

## 5. Đánh giá

**RQ1 — Tầng 1 vs B1 vs B2**, cả 3 dùng chung bước tìm ứng viên (`keep_all_edges=True`):
- `missed` = DEP không có trong hàng đợi; `allow_FP` = NONE nằm trong tập tự cho phép; `review_size`.
- Chia theo archetype. Ghi rõ: hàng đợi Tầng 1 ⊇ B1 theo cấu trúc → khác biệt nằm ở A4 (config) và A7 (lưu lượng lạc).
- Kiểm định: **McNemar exact bắt cặp theo cạnh** (thay Wilcoxon theo trial — trial chạy cùng cụm cùng tuần, không độc lập; lần cũ ra p = 1,0 vì hiệu số bằng 0).
- Nhiễu (N1, N2): báo riêng — có nằm trong allow/queue với đúng nhãn không.

**RQ2 — Tầng 2 trên tập cố định:** đưa thẳng mọi cạnh A3, A4, A5, A6, A7 (90 cạnh) vào Tầng 2, bất kể Tầng 1 xếp đâu.
- Báo theo archetype: DEP được xác nhận (CONFIDENT) / NONE bị xác nhận nhầm / DEP bị bác bỏ. Kèm khoảng tin cậy Wilson.
- Chạy 1 lần cho tất cả (temperature 0); chạy 3 lần trên ~20 cạnh để báo độ dao động.
- Phần end-to-end (Tầng 1 → Tầng 2 thật) chỉ báo mô tả; ghi giới hạn A5 không bao giờ được chuyển lên.

## 6. Thay đổi code tối thiểu

**Tầng 1 (không đổi thuật toán):**
- `traffic_collector.py`: thêm query byte TCP làm tín hiệu hoạt động (tổng cửa sổ + theo ngày); tham số hóa `tcp_reporter`.
- Lọc namespace: query theo **nguồn** (hoặc gồm cả `boutique`, `datastores`); `trial_scope.py` chia trial theo namespace nguồn thay cho `owner_map`.
- Cạnh lỗi cao: **không sửa** (lỗi chỉ gắn cờ `unstable`, không đổi trạng thái — đúng mục tiêu giảm FN).

**Tầng 2 giai đoạn 2 — đề xuất phương án A (quy trình cố định):**
1. Từ khóa sinh tất định từ cạnh: tên service đích, FQDN, port, tên biến env có giá trị trỏ tới đích.
2. Code tự gọi: traffic mở rộng (trả thêm giao thức), grep code (bỏ file sinh, lấy ±5 dòng, giới hạn mỗi file), docs, PR.
3. **1 lần gọi LLM** (temperature 0): gán mỗi đoạn là CALL / CONFIG_READ / MENTION, kèm trích dẫn nguyên văn; code kiểm trích dẫn.
4. **Luật kết luận do code quyết:**
   - Có CALL (ngoài `legacy/` không được import) và (có traffic hoặc config sạch) → **CONFIDENT**
   - Có CALL, không traffic, không config → **NEEDS_MONITORING** (vẫn ở hàng đợi)
   - Không traffic, config `SERVICE_NOT_FOUND`, không CALL → **REJECTED_WITH_EVIDENCE**
   - Còn lại → **INSUFFICIENT_BASIS** (vẫn ở hàng đợi)
   - Có traffic thật thì **không bao giờ loại**; tỉ lệ lỗi không phải bằng chứng chống; docs/PR/MENTION **không bao giờ** nâng cạnh.
- Gatekeeper/`service_dirs`: thêm service cấy (lần trước 403 với redis-cart).

**Đánh giá:** file GT thêm cột archetype + 3 nhãn; thêm McNemar + Wilson; baseline dùng chung ứng viên.

## 7. KHÔNG làm

RQ3 hysteresis · VictoriaLogs · Audit Log/Continuity Monitor trên cụm · đổi kind sang k3s · luật "Tầng 2 quét mọi service mới" cho A5 · vòng ReAct nhiều bước (nếu chọn A) · STALE_PERMISSION · Policy Impact Validator · dashboard · fit lại trọng số Tầng 1 (giữ trọng số đặt tay; ghi rõ `volume_reference` lấy từ môi trường cũ).

## 8. Danh sách file sẽ thay đổi

| File | Thay đổi |
|---|---|
| `infra/scenarios/synth_pool.py` (mới) | Sinh thành phần cố định 10 cạnh/trial, GT 3 nhãn + archetype |
| `infra/synthetic/templates/` (mới) | 3 template `main.py`, README, PR giả lập, `legacy/` |
| `infra/synthetic/Dockerfile` (mới) | Image `kltn-synth:1` + stub OB |
| `infra/scenarios/render_manifests.py` | Render namespace/trial, Deployment+Service+SA cho service cấy, `datastores` |
| `infra/scripts/01_install_tools.sh` | amd64 → arm64 |
| `infra/scripts/03_install_istio.sh` | Ghim phiên bản Istio |
| `infra/scripts/05_deploy_synth.sh` (mới), `07_verify.sh` | Deploy + kiểm ngày 0 |
| `tier1_inference/tier1/traffic_collector.py` | Query byte TCP, lọc theo nguồn, `tcp_reporter` |
| `tier1_inference/tier1/evaluation.py` | `missed`/`allow_FP` theo archetype, McNemar, Wilson |
| `orchestration/orchestration/trial_scope.py` | Chia trial theo namespace nguồn |
| `tier2_agent/tier2_agent/` (brain/quy trình mới) | Phương án A (nếu duyệt) |
| `infra/scripts/12_tier2_code_benchmark.py` | Đưa thẳng tập cố định vào Tầng 2 (RQ2) |
| Test tương ứng | Cho mọi file trên |

## 9. Quyết định (Bin chốt 02/12)

1. GT 3 nhãn DEP / ALLOW_NONDEP / NONE, nhiễu đánh giá riêng — **đồng ý**.
2. Cắt RQ3 hysteresis — **đồng ý**.
3. Tầng 2 giai đoạn 2 — **phương án A** (quy trình cố định, 1 lần gọi LLM, code kết luận). Chương 3 phần Tầng 2 sẽ viết lại.
4. Oracle — **giữ gói Free** (không PAYG). Rủi ro thu hồi/out of capacity chấp nhận; giảm bằng cron backup Prometheus + kế hoạch B.

## 9b. Trạng thái code (02/12)

| Phần | Trạng thái |
|---|---|
| `infra/synthetic/` (synth_pool, codegen, runtime, render_synth, Dockerfile, build.sh) | Xong + test (`infra/tests/test_synth.py`); 120 file code sinh ra đã chạy thử với stub gRPC thật của OB (chỉ lỗi mạng, không sai field) |
| `08_export_trial_data.py --synth-manifest` (chia theo nguồn, GT 3 nhãn) | Xong + test |
| `traffic_collector.py` byte TCP (`tcp_long_lived`) | Xong + test |
| Script ARM: `01` (arm64, ghim Istio 1.27.1), `02` (thư mục Prometheus), `03b_prometheus_persist.sh`, `05_deploy_synth.sh` (OB ghim v0.10.2), `07b_verify_day0.sh` | Xong, kiểm cú pháp; **chưa chạy trên VM** |
| `tier1/eval_synth.py` — RQ1: kết cục từng cạnh theo loại, McNemar exact theo cạnh, Wilson, liệt kê cặp chưa nhãn | Xong + test |
| `tier2_agent/fixed_pipeline.py` + `llm/labeling.py` — Tầng 2 phương án A (từ khóa tất định, đoạn ±5 dòng, 1 lần gọi LLM gán nhãn, kiểm trích dẫn nguyên văn, luật kết luận) | Xong + test (chạy trên code service cấy thật) |
| `infra/scripts/13_tier2_rq2.py` — RQ2 offline: đưa thẳng A3–A7 vào Tầng 2, chấm theo loại, đo dao động | Xong + test đường ống (labeler giả "oracle", KHÔNG phải số liệu) |
| Nối phương án A vào Batch Orchestrator (đường end-to-end) | Chưa — sau khi có dữ liệu thật |

## 10. Lịch

| Ngày | Việc |
|---|---|
| 02–05/12 | Bin tạo VM + kiểm image OB arm64; code sinh kịch bản, template, image, render, sửa collector |
| 05/12 | Chốt kế hoạch B nếu ARM không ổn |
| 06–07/12 | Deploy, kiểm ngày 0 |
| 08–14/12 | Thu 7 ngày; song song code Tầng 2 phương án A, đánh giá |
| 15–19/12 | Chạy Tầng 1 + Tầng 2, phân tích, Chương 4 |

(Lịch cũ 28/11 trễ 4 ngày vì chờ chốt.)

## Nguồn gốc đợt 2 (chụp trên VM 12/12/2026 08:28 UTC, `~/provenance_dot2.txt`)

| Thành phần | Giá trị trên VM | Khớp repo |
|---|---|---|
| image `kltn-synth:1` | `sha256:499614240bae8cdd235d6596b7cf99f3aafec987e5627c8aa60fd56e3e9fbabb` (bản có sửa A7) | – |
| `synthetic/runtime/synth_runtime.py` | `d1c75cb3…b47f` | có (`BURST_GAP_SECONDS = 20`) |
| `synthetic/runtime/synth_clients.py` | `6b92b073…e1aa4` | có |
| `synth_meta/manifest.json` | `597201f7…455b7f` | có: trùng byte với `codegen.py --window-start 2026-12-11` sinh lại |
| kubectl / Istio | v1.32.11 / 1.27.1 (client, control plane, data plane) | – |

Hash đầy đủ: synth_runtime.py `d1c75cb3c6a778b6cb83e8d8e49696119d9887f2ad8c87d1094ae7f0370fb47f`, synth_clients.py
`6b92b073eb82bb395112fb12eb4dbee894a3295e9b4fe1a225a22479c28e1aa4`, manifest.json
`597201f7167e0050e357f2bf810a4c5f2c2b4b9cfc3e213489f9a76cd9455b7f`.
Kiểm ngày 0 (12/12 07:57 UTC): `07b_verify_day0.sh` ĐẠT; 45/45 cạnh HTTP/gRPC chạy cả ngày có lưu lượng
(15 N2 mang tên canonical `vmagent`, xem TIER2_AGENT_V2.md mục 14).
