# Tầng 2 v2: khám phá phụ thuộc bằng quét tĩnh + agent có kiểm chứng

Bản nháp 10/12/2026. Bin đã đồng ý hướng đi, chờ duyệt chi tiết và danh sách file (mục 11) trước khi code.

## 0. Vì sao có v2

**Benchmark ReAct ngày 04/11** (89 phiên hợp lệ, `gpt-4.1-2025-04-14`) cho thấy 4 vấn đề:

| Vấn đề | Số liệu thật | Nguyên nhân |
|---|---|---|
| Recall rất thấp khi chỉ tính CONFIDENT | 5 / 45 phiên dương (0,111) | 26/45 phiên tìm đúng code nhưng bị luật corroboration hạ bậc |
| FP do không có chiều | cả 4 FP | giả thuyết "A gọi B" không ràng buộc ai là nguồn |
| Nhầm stub proto | 8 phiên | agent đọc `demo_pb2_grpc.py` rồi tưởng là lời gọi |
| Không ổn định | 22/30 cạnh đổi kết luận giữa các lần chạy | kết luận cuối do LLM quyết |

**Lỗi thiết kế lớn hơn:** Tầng 2 v1 chỉ **kiểm tra** những cạnh được đưa tới. Trong RQ2 cũ, các cạnh A3–A7 được lấy thẳng từ ground truth. Ngoài đời không có ground truth. Dưới default-deny, cạnh nào không lọt vào danh sách sẽ bị chặn, ví dụ job chỉ chạy cuối quý (A5: không traffic, không config). Vì vậy Tầng 2 phải **đi tìm cạnh**.

**Phương án A** (quy trình cố định, `fixed_pipeline.py`) giải quyết được độ ổn định, nhưng không còn là agent: không tự điều hướng, không đi theo wrapper. v2 giữ phương án A làm một cấu hình so sánh (B2).

## 1. Luận điểm và câu hỏi nghiên cứu

> Tầng 1 tìm những gì **đã chạy** (traffic). Lớp quét tĩnh tìm những gì **có thể chạy** (code, config). Agent trả lời những gì máy quét **không tự trả lời được**. Lưới an toàn xử lý phần **không thể biết trước**.

- **RQ2a (khám phá):** thêm lớp quét tĩnh thì độ phủ ứng viên (Candidate Recall) tăng bao nhiêu so với chỉ dùng Tầng 1?
- **RQ2b (giá trị của agent):** trên những điểm gọi mà máy quét không phân giải được, agent có kiểm chứng trả lời đúng được bao nhiêu so với (i) không dùng LLM và (ii) quy trình cố định?
- **RQ2c (an toàn):** tỉ lệ cạnh thật bị đề xuất loại nhầm (Unsafe Exclusion Rate) là bao nhiêu, và khối lượng việc admin phải xem giảm bao nhiêu?

**Không hứa tìm hết.** Phần không phát hiện được sẽ được đo, báo cáo, và đưa sang lưới an toàn (mục 7).

## 2. Kiến trúc

```
              ┌──────────────── Tầng 1 (đã có) ────────────────┐
traffic ────► │ STRONG / WEAK / CLEAN_CONFIG_MATCH / ...         │──┐
config  ────► └──────────────────────────────────────────────────┘  │ C_traffic ∪ C_config
                                                                    ▼
source  ────► [S] Lớp quét tĩnh (không LLM) ──► điểm gọi mạng ──► hợp nhất ứng viên C
k8s     ────►      ├─ RESOLVED   → cạnh C_static                    │
                   ├─ UNRESOLVED → câu hỏi cho agent ──► [A] Agent ─┤ chứng cứ có cấu trúc
                   └─ OPAQUE     → đánh dấu service "mù"            ▼
                                                         [V] Bộ kiểm E1–E4 (không LLM)
                                                                    ▼
                                                         [R] Bảng luật → R / Q / X
                                                                    ▼
                                         hàng đợi duyệt (dashboard) + lưới an toàn [N]
```

Nguyên tắc chung:
- **LLM không bao giờ ra nhãn cuối.** Agent chỉ nộp chứng cứ. Nhãn do bộ kiểm và bảng luật tất định quyết định. Đây là cách xử lý vấn đề không ổn định.
- **Chiều cạnh cố định theo cấu tạo.** Nguồn luôn là service chứa điểm gọi; agent chỉ được hỏi "đích là gì". Đây là cách xử lý FP do không có chiều.
- **Mọi tool đều chỉ đọc**, giới hạn trong thư mục source của service (giữ `security.py` hiện có).

## 3. [S] Lớp quét tĩnh

Đầu vào: thư mục source của từng service, cộng tài nguyên Kubernetes (dùng lại `tier1.config_collector` và `cluster_context`). Phạm vi PoC: **Python**, dùng module `ast` chuẩn.

### 3.1. Tìm điểm gọi mạng
Một **điểm gọi** (call site) là một lời gọi AST tới API mạng đã biết:

| Nhóm | Mẫu nhận diện |
|---|---|
| HTTP | `requests.get/post/...`, `requests.Session().*`, `httpx.*`, `urllib.request.urlopen` |
| gRPC | `grpc.insecure_channel(addr)` / `secure_channel` → gắn với `*Stub(channel)` → `stub.Method(...)` |
| Redis | `redis.Redis(host=..)`, `redis.from_url(..)`, `redis.StrictRedis` |
| Postgres | `psycopg.connect(..)`, `psycopg2.connect(..)` |
| Socket thô | `socket.create_connection(..)`, `socket.socket().connect(..)` |

- File stub sinh tự động (`*_pb2.py`, `*_pb2_grpc.py`) **không** được coi là nơi chứa điểm gọi, chỉ dùng để biết tên Stub. Đây là cách xử lý lỗi nhầm stub.
- File test (`test_*.py`, `tests/`) được quét nhưng gắn cờ `in_test=True` (mặc định không sinh cạnh).

### 3.2. Phân giải đích
Với mỗi điểm gọi, phân giải biểu thức địa chỉ theo thứ tự, trong phạm vi một module:
1. Hằng chuỗi, hằng cấp module, f-string và phép nối chuỗi gồm các phần đã biết.
2. `os.environ[...]`, `os.getenv(.., default)`: tra env của Deployment/ConfigMap qua Config Collector. Có default thì ghi cả hai nguồn.
3. Thuộc tính `self.x` gán trong `__init__` từ một trong các dạng trên.
4. Host:port được ánh xạ sang Service trong cụm (cả 3 dạng: tên ngắn, `svc.ns`, FQDN).

Kết quả mỗi điểm gọi có một trong 3 trạng thái:
- **RESOLVED**: ra được `(nguồn, đích, cổng, giao thức)` → thành cạnh `C_static`.
- **UNRESOLVED**: có điểm gọi nhưng đích đi qua thứ máy quét không lần được (tham số hàm, dict tra cứu, file config đọc lúc chạy, wrapper nhiều tầng) → thành **câu hỏi cho agent**.
- **OPAQUE**: không thể phân tích tĩnh (`eval`, `importlib` với tên động, host lấy từ input người dùng) → **service mù** (mục 7).

### 3.3. Đồ thị gọi và điểm vào
- **Đồ thị import**: module nào không được import từ điểm vào thì là code chết (ví dụ `legacy/` trong D1).
- **Điểm vào**: khối `if __name__ == "__main__"`, đích của `threading.Thread(target=..)`, scheduler, handler web có decorator route, lệnh trong CronJob/Deployment `command`.
- **Đồ thị gọi có giới hạn** (độ sâu mặc định 8, chỉ lần theo tên tĩnh). Dùng cho E3 (mục 5) và để xếp ưu tiên.

### 3.4. Tài nguyên Kubernetes thêm
Ngoài env/ConfigMap (Tầng 1 đã đọc): `CronJob` (lộ ra job ngủ và lịch chạy), Istio `ServiceEntry`, chuỗi kết nối DB trong Secret. Với Secret chỉ đọc **tên khoá và host**, không ghi giá trị vào DB hay log.

## 4. [A] Agent

### 4.1. Khi nào agent được gọi
Agent chỉ nhận 2 loại việc, không nhận "đọc hết hệ thống":
1. **Điểm gọi UNRESOLVED**: câu hỏi dạng "lời gọi ở `clients/pay.py:24` trong service `otter-api` đi tới đâu, và có chạy được từ điểm vào không?".
2. **Cạnh WEAK / hàng đợi của Tầng 1 mà máy quét không tìm thấy điểm gọi nào**: câu hỏi dạng "service `otter-api` có code gọi tới `lynx-worker:8080` không?". Đây là phần verification còn giữ lại.

### 4.2. Bộ tool (chỉ đọc)
| Tool | Làm gì |
|---|---|
| `list_files(dir)` | liệt kê file trong source của service |
| `search_code(pattern)` | tìm theo chuỗi/regex, trả file:dòng |
| `read_file(path, start, end)` | đọc đoạn file có số dòng |
| `find_definition(name)` | tìm nơi định nghĩa hàm/lớp/biến (dựa trên AST) |
| `find_references(name)` | tìm nơi dùng (dựa trên AST) |
| `resolve_config(key)` | tra env/ConfigMap/Secret-host của service |
| `traffic_window(src, dst, days)` | lưu lượng cửa sổ dài; **trả `NO_LONGER_HISTORY` khi không có dữ liệu dài hơn, không trả 0** |
| `submit_evidence(...)` | nộp chứng cứ, kết thúc phiên |

### 4.3. Chứng cứ có cấu trúc (`submit_evidence`)
```json
{
  "question_id": "q-otter-api-7",
  "verdict": "CALLS | NO_CALL | CANNOT_DETERMINE",
  "destination": {"service": "lynx-worker", "port": 8080, "protocol": "HTTP"},
  "call_site": {"file": "clients/pay.py", "line": 24},
  "chain": [
    {"file": "main.py", "line": 88, "symbol": "main", "quote": "run_jobs()"},
    {"file": "jobs.py", "line": 12, "symbol": "run_jobs", "quote": "PayClient(cfg).charge(x)"},
    {"file": "clients/pay.py", "line": 24, "symbol": "PayClient.charge", "quote": "requests.post(self.url, ...)"}
  ],
  "address_trace": [
    {"file": "clients/pay.py", "line": 9, "quote": "self.url = cfg['pay_url']"},
    {"config": "env:PAY_ENDPOINT", "value_host": "lynx-worker"}
  ]
}
```
- `chain` đi từ điểm vào tới điểm gọi. `address_trace` đi từ biểu thức địa chỉ tới giá trị.
- Không có trường "độ tin cậy" do LLM tự chấm.

### 4.4. Ngân sách
Mỗi câu hỏi: tối đa 12 lời gọi tool, 40 nghìn token đầu vào. Hết ngân sách thì nhận `CANNOT_DETERMINE` → nhóm Q (không bao giờ thành X).

## 5. [V] Bộ kiểm E1–E4 (tất định)

| Mức | Kiểm gì | Cách kiểm |
|---|---|---|
| **E1** trích dẫn có thật | mọi `quote` tồn tại đúng ở file:dòng (cho lệch ±2 dòng) | so chuỗi sau chuẩn hoá khoảng trắng |
| **E2** đúng là lời gọi mạng | `call_site` là một điểm gọi trong danh sách của [S] (hoặc nằm trong một wrapper gọi tới điểm đó) | tra kết quả quét AST |
| **E3** chạy được | mỗi bước trong `chain` là một lời gọi AST có thật từ hàm trước sang hàm sau, bắt đầu từ một điểm vào, không đi qua module không được import | đồ thị gọi + đồ thị import của [S] |
| **E4** khớp cấu hình | `address_trace` kết thúc ở hằng hoặc ở khoá config có thật; host:port ánh xạ được sang Service trong cụm | Config Collector + `cluster_context` |

Mỗi mức trả `PASS`, `FAIL` hoặc `UNKNOWN`. `UNKNOWN` dùng khi phân tích tĩnh không quyết được (ví dụ gọi qua `getattr`), **không** quy về FAIL.

Cạnh RESOLVED của [S] cũng đi qua E2–E4 (E1 hiển nhiên đạt), để cạnh từ máy quét và cạnh từ agent được xếp nhóm cùng một luật.

## 6. Bảng luật R / Q / X

| Nhóm | Điều kiện | Ý nghĩa cho admin |
|---|---|---|
| **R** đề xuất cho phép | E1–E4 đều PASS | xem nhanh, duyệt hàng loạt được |
| **Q** cần xem | có ít nhất một UNKNOWN; hoặc `CANNOT_DETERMINE`; hoặc mâu thuẫn với Tầng 1 (ví dụ có traffic nhưng E3 FAIL) | phải xem chứng cứ |
| **X** đề xuất loại | E3 = FAIL **chắc chắn** (module không được import / hàm không ai gọi / nhánh `if False`) **và** không có traffic trong cửa sổ dài | ưu tiên thấp, vẫn hiển thị |

- E1 hoặc E2 FAIL: chứng cứ bị bác, câu hỏi quay về Q kèm lý do (agent bịa trích dẫn được ghi lại để đo).
- **X không phải tự chặn.** Công cụ chỉ thu hẹp phạm vi, admin duyệt cuối (mục tiêu chốt 05/11).
- Cạnh STRONG của Tầng 1 giữ nguyên; Tầng 2 chỉ thêm chứng cứ code nếu có.

## 7. [N] Lưới an toàn

1. **Service mù.** Gắn cờ khi: có điểm gọi OPAQUE; còn điểm gọi UNRESOLVED sau agent; ngôn ngữ chưa hỗ trợ (các service Go/C#/Node/Java của Online Boutique rơi vào đây); không có source. Báo cáo kèm khuyến nghị: không áp default-deny chặt cho egress của service mù ngay đợt đầu.
2. **Áp chính sách theo giai đoạn.** Khuyến nghị dùng chế độ chỉ ghi log trước khi chặn thật, nếu CNI/mesh hỗ trợ. PoC **không** cài phần này; chỉ xuất khuyến nghị theo từng service.
3. **Continuity Monitor + ngoại lệ khẩn cấp** (đã có): lớp cuối khi chặn nhầm.
4. **Cạnh chưa từng quan sát.** Cạnh R/Q không có traffic trong cửa sổ được gắn cờ `never_observed`. Nếu bị chặn, Continuity Monitor đưa lên đầu hàng ngoại lệ. Nếu có lịch CronJob thì cảnh báo trước giờ chạy.

## 8. Hợp nhất với Tầng 1 và lưu trữ

- Ứng viên: `C = C_traffic ∪ C_config ∪ C_static`, khoá theo `(nguồn, đích, cổng, giao thức)`. Mỗi cạnh ghi rõ đến từ nguồn nào (để đo đóng góp của từng nguồn).
- Bảng mới (orchestration DB, append-only, một module ghi duy nhất):
  - `tier2_call_sites`: kết quả quét [S].
  - `tier2_evidence`: chứng cứ agent + kết quả E1–E4 + nhóm R/Q/X.
- Dashboard trang "Tầng 2": hiển thị chuỗi gọi dạng từng bước, có link tới file:dòng. Trang "Hàng đợi duyệt": thêm cột nhóm R/Q/X và cờ service mù.

## 9. Đánh giá

### 9.1. Các cấu hình
| Mã | Gồm | Trả lời |
|---|---|---|
| **B0** | chỉ Tầng 1 | mốc |
| **B1** | Tầng 1 + [S] + [V] + [R], **không LLM** (UNRESOLVED → Q) | quét tĩnh tự nó được bao nhiêu |
| **B2** | B1 + phương án A cho các câu hỏi | quy trình LLM cố định |
| **B3** | B1 + agent, **tắt E3** | kiểm chuỗi gọi đóng góp bao nhiêu |
| **B4** | B1 + agent + E1–E4 đầy đủ | hệ thống đề xuất |

ReAct v1 (04/11) giữ làm số liệu tham chiếu lịch sử, không chạy lại.

### 9.2. Chỉ số
- **Candidate Recall** = |C ∩ DEP| / |DEP|.
- **Retained Recall** = DEP rơi vào R hoặc Q / |DEP|.
- **Unsafe Exclusion Rate** = DEP rơi vào X / |DEP|. Đây là chỉ số an toàn quan trọng nhất.
- **Precision_R** = DEP trong R / |R|.
- **Khối lượng việc admin** = |Q| (và |Q| / |C|). Manual Investigation Reduction = 1 − |Q|/|C|.
- **Độ ổn định**: chạy B2–B4 3 lần, đo tỉ lệ cạnh giữ cùng nhóm.
- **Chi phí**: số lời gọi LLM, token, thời gian.
- **Tỉ lệ trích dẫn bịa**: số chứng cứ trượt E1.

Hai bài toán chấm riêng: DEP so với phần còn lại; (DEP + ALLOW_NONDEP) so với NONE. Khoảng tin cậy bằng **cluster bootstrap theo trial**, kèm bảng theo từng archetype (A1–A7, N1–N2).

### 9.3. Bộ dữ liệu
- **D1**: đợt đang thu trên Oracle (15 trial × 10 cạnh + nhiễu, cửa sổ 11–17/12).
  - **Thừa nhận trước:** D1 dễ với máy quét. A3 hardcode địa chỉ, A5 gọi thẳng trong nhánh hiếm, mồi nhử nằm gọn trong `legacy/` không import. Dự kiến B1 đã bắt gần hết, agent ít việc. Nếu kết quả đúng như vậy thì báo cáo đúng như vậy.
  - Giá trị của D1: chứng minh **quét tĩnh làm A5 hiện ra** (A5 vô hình với mọi phương pháp dựa trên traffic và config).
- **D2**: bộ code khó, chạy offline, không cần cụm. Mục đích: đo agent trên những thứ máy quét bó tay.
  - Mẫu dương: địa chỉ qua tham số hàm nhiều tầng; dict tra cứu tên dịch vụ; file YAML đọc lúc khởi động; factory tạo client; decorator retry bọc lời gọi; địa chỉ ghép từ nhiều biến env.
  - Mẫu âm khó: hàm có định nghĩa nhưng không ai gọi; chỉ được gọi từ test; sau cờ tính năng tắt trong config; module được import nhưng hàm gọi mạng không dùng.
  - Mẫu OPAQUE: `importlib` tên động, host do người dùng nhập.
  - **Nhãn D2 lấy bằng chạy thật, không gán tay**: chạy từng điểm vào với client mạng giả (mock) ghi lại đích thực sự được gọi; nhánh hiếm được ép bằng test. Có test chứng minh mock tương đương hành vi (cùng đích, cùng cổng).
  - Quy mô dự kiến: khoảng 20 service, 60–80 điểm gọi. Chốt khi làm.
- **D3** (tuỳ chọn, chỉ làm nếu còn thời gian): một repo mã nguồn mở Python nhỏ, không do mình viết.

## 10. Giới hạn đã biết

- Chỉ hỗ trợ Python. Service ngôn ngữ khác thành service mù.
- Không phát hiện: service discovery lúc chạy (Consul, DNS SRV), URL từ người dùng, plugin nạp động, image không có source.
- D1 và D2 do chính nhóm viết, nên dù đã đổi kiểu viết và tên vẫn có thiên lệch. Phải ghi rõ trong báo cáo.
- E3 dựa trên đồ thị gọi tĩnh nên không thấy gọi qua `getattr`, dispatch động → trả UNKNOWN (an toàn, nhưng tăng Q).

## 11. Danh sách file (chờ Bin duyệt)

**Mới: lớp quét tĩnh** (`tier2_agent/tier2_agent/static/`)
- `call_sites.py`: tìm điểm gọi mạng bằng AST (mục 3.1).
- `resolve.py`: phân giải biểu thức địa chỉ (mục 3.2).
- `call_graph.py`: đồ thị import, điểm vào, đồ thị gọi giới hạn (mục 3.3).
- `k8s_targets.py`: host:port → Service; CronJob, ServiceEntry, Secret-host (mục 3.4). Dùng lại `tier1.config_collector`, `tier1.cluster_context`.
- `scan.py`: chạy [S] cho một service, trả danh sách điểm gọi + cạnh `C_static`.

**Mới: agent v2** (`tier2_agent/tier2_agent/v2/`)
- `evidence.py`: schema chứng cứ (mục 4.3).
- `nav_tools.py`: `list_files`, `search_code`, `read_file`, `find_definition`, `find_references`, `resolve_config`.
- `agent.py`: vòng lặp agent theo câu hỏi, có ngân sách. Dùng lại `llm/client.py`, `security.py`, `observer.py`.
- `verifier.py`: E1–E4.
- `rules.py`: bảng R/Q/X.
- `coverage.py`: cờ service mù, cờ `never_observed`.
- `pipeline.py`: hợp nhất ứng viên, chạy đủ 5 cấu hình B0–B4.

**Sửa**
- `tier2_agent/tier2_agent/tools/traffic_window.py`: trả `NO_LONGER_HISTORY` thay vì 0.
- `orchestration/orchestration/db.py`: thêm 2 bảng `tier2_call_sites`, `tier2_evidence`.
- `orchestration/orchestration/tier2_store.py` (mới): nơi duy nhất ghi 2 bảng trên.
- `orchestration/orchestration/batch.py`, `replay.py`: bước tier2 gọi pipeline v2 (đang bỏ qua).
- `orchestration/tests/test_write_boundaries.py`: thêm ranh giới cho 2 bảng mới.
- Dashboard (`api/readers.py`, `web/app.js`): trang Tầng 2 hiển thị chuỗi gọi, hàng đợi thêm cột R/Q/X. **Làm sau cùng**, sau khi có số liệu.

**Mới: đánh giá và dữ liệu**
- `tier2_agent/eval/metrics.py`, `bootstrap.py`, `run_configs.py`.
- `infra/d2/`: code D2 + `oracle_run.py` (chạy với mock để lấy nhãn) + test tương đương.

**Test** cho từng module ở `tier2_agent/tests/static/`, `tier2_agent/tests/v2/`.

**Không đụng**: Tầng 1, cụm Oracle, Prometheus, dữ liệu đang thu, `main`, file docx nộp.

## 12. Lịch

| Thời gian | Việc |
|---|---|
| 11–18/12 | [S] quét tĩnh + [V] + [R] + B1 chạy được trên source D1 (chưa cần traffic) |
| 18–25/12 | agent + nav tools; export D1; chạy thử B0–B4 trên D1; dựng D2 |
| 25/12–08/01 | chạy đủ 5 cấu hình × 3 lần trên D1 và D2; viết số vào báo cáo |
| 08/01 | **chốt phạm vi**, không thêm tính năng |
| sau 08/01 | dashboard Tầng 2, viết báo cáo |

## 13. Cần Bin chốt

1. Model cho agent: giữ `gpt-4.1-2025-04-14` như benchmark 04/11 (so sánh được với số cũ) hay đổi?
2. Nhóm X: đồng ý "vẫn hiển thị, ưu tiên thấp", không tự loại?
3. D2: khoảng 20 service / 60–80 điểm gọi có ổn không?
4. Dashboard Tầng 2 để sau 08/01 có được không?

## 14. Trạng thái code và changelog

### 10/12/2026: lớp quét tĩnh [S], bộ kiểm [V], bảng luật [R], cấu hình B0/B1

Đã có (299 test tier2 pass; tier1 427, orchestration 206, infra 80 không đổi):

| File | Nội dung |
|---|---|
| `tier2_agent/static/models.py` | CallSite, Target, Reachability, StaticEdge, TraceStep |
| `tier2_agent/static/source_index.py` | **(thêm so với mục 11)** chỉ mục module/import/hàm/lớp/phép gán, dùng chung cho quét, đồ thị gọi và (sau này) tool điều hướng của agent |
| `tier2_agent/static/call_sites.py` | tìm điểm gọi: requests/httpx/urllib, gRPC channel, redis, psycopg/psycopg2/asyncpg, socket; instance `Session`/`httpx.Client(base_url)` |
| `tier2_agent/static/resolve.py` | phân giải địa chỉ (mục 3.2) + chuẩn hoá host -> Service |
| `tier2_agent/static/call_graph.py` | đồ thị import, điểm vào (lệnh container, `__main__`, decorator đăng ký), BFS đồ thị gọi, chuỗi gọi |
| `tier2_agent/static/k8s_targets.py` | đọc manifest YAML / dump `kubectl -o json`: Service, env (kể cả ConfigMap), CronJob, ServiceEntry |
| `tier2_agent/static/scan.py`, `cli.py` | chạy cho từng service; CLI ghi JSON và in bảng theo archetype |
| `tier2_agent/v2/evidence.py` | Question, Evidence + JSON Schema (không có trường độ tin cậy) |
| `tier2_agent/v2/verifier.py` | E1–E4 |
| `tier2_agent/v2/rules.py` | R/Q/X, gộp nhiều chứng cứ của 1 cạnh |
| `tier2_agent/v2/coverage.py` | cờ service mù, ghi chú `never_observed` (kèm lịch CronJob nếu có) |
| `tier2_agent/v2/pipeline.py` | hợp nhất ứng viên, B0–B4 (B2–B4 nhận câu trả lời từ ngoài vào) |
| `tier2_agent/eval/archetypes.py` | bảng theo archetype so với ground truth |

**Khác so với mục 11:**
- `k8s_targets.py` tự đọc manifest bằng PyYAML, **không** import `tier1.config_collector`: tier2 hiện không phụ thuộc tier1 và Config Collector cần K8sReader sống. Đầu vào trên VM là bản dump `kubectl get deploy,sts,ds,cronjob,svc,cm,serviceentry -A -o json`.
- Thư mục đánh giá đặt trong package: `tier2_agent/tier2_agent/eval/`.
- Thêm `source_index.py` và `static/cli.py`.
- Phân giải địa chỉ **không** lần tham số qua nơi gọi (kể cả 1 tầng). Đây là ranh giới cố ý giữa B1 và agent; ghi vào giới hạn của B1 trong báo cáo.

**Chạy thử trên source D1** (sinh lại bằng `codegen.py --window-start 2026-12-11`, manifest `synth.yaml` + manifest Online Boutique). Đây là kết quả **chỉ từ source, chưa có traffic**, không phải số liệu chính thức:

| Archetype | Nhãn | Nhóm B1 | Số cạnh |
|---|---|---|---|
| A1, A2, A3, A4, **A5** | DEP | R | 15, 15, 30, 15, 15 |
| A6, A7 | NONE | Q (code chết, chờ traffic để xác nhận X) | 15, 15 |
| N1, N2 | ALLOW_NONDEP | R | 15, 15 |

- 150/150 điểm gọi phân giải được, 0 câu hỏi cho agent, 0 cạnh ngoài ground truth.
- Đúng như mục 9.3 đã thừa nhận: D1 dễ với máy quét. Điểm đáng giá là **A5 hiện ra** (15/15), trong khi mọi phương pháp dựa trên traffic và config đều không thấy.
- Khi có traffic (sau 18/12): A6 dự kiến thành X (không traffic); A7 có traffic lạc nên thành Q với cờ `traffic_contradicts_code`.

### 12/12/2026: agent, tool chỉ đọc, runner, cầu nối Tầng 1

| File | Nội dung |
|---|---|
| `tier2_agent/v2/nav_tools.py` | 7 tool chỉ đọc (mục 4.2). Chặn path tuyệt đối / `..` / symlink ra ngoài; đầu ra qua `sanitize` + `check_injection`; Secret không bao giờ trả giá trị. Đọc được cả file config (YAML/JSON/INI…) trong source, không chỉ `.py` |
| `tier2_agent/v2/llm.py` | client 1-hành-động (OpenAI / Anthropic / kịch bản cho test), temperature 0, `client_from_env()` đọc `TIER2_PROVIDER`, `TIER2_MODEL`, khoá trong biến môi trường |
| `tier2_agent/v2/agent.py` | vòng lặp: mỗi lượt 1 hành động (gọi tool / nộp chứng cứ); ngân sách 12 tool, 40k token đầu vào; sai schema tối đa 2 lần; lỗi API -> CANNOT_DETERMINE cho câu đó, không dừng cả đợt |
| `tier2_agent/v2/run.py` | chạy đầu-cuối theo từng trial: quét -> câu hỏi -> agent -> B0/B1/B3/B4; ghi `answers_rep<N>.jsonl` từng dòng, `--resume`, `--dry-run` |
| `tier2_agent/eval/tier1_bridge.py` | chạy lại `run_tier1` trên file trial -> `Tier1Candidate` + tra traffic cho tool |
| `tier2_agent/tools/traffic_window.py` (sửa) | trả `NO_LONGER_HISTORY` khi không có dữ liệu dài bằng cửa sổ hỏi, không trả 0 |

320 test tier2 pass.

**Khác so với mục 4/9:**
- B3 và B4 dùng chung câu trả lời của agent (B3 chỉ tắt E3 ở bước luật) -> 1 lần chạy agent cho cả hai, tiết kiệm chi phí và loại bỏ khác biệt do dao động LLM giữa hai cấu hình.
- Schema gửi cho LLM bỏ `if/then` và đổi `oneOf` -> `anyOf` (một số API không nhận); kiểm đầy đủ vẫn chạy ở local.
- B2 (quy trình cố định) chỉ trả lời được câu hỏi EDGE_CHECK (cần biết đích trước để sinh từ khoá); câu UNRESOLVED_SITE để ngỏ. Đây chính là khác biệt verification / discovery, ghi rõ khi báo cáo. Chưa nối B2 vào `run.py`.

**Chưa chạy với LLM thật.** Cần Bin đặt khoá trên máy và chạy (lệnh trong docstring `run.py`).

### 12/12/2026 (chiều): nhiều phát hiện / câu hỏi, bộ D2, chỉ số

- **1 câu hỏi nhận tối đa 6 phát hiện** (`evidences`): 1 helper HTTP dùng chung có thể gọi nhiều đích từ cùng 1 điểm gọi. Mỗi phát hiện được kiểm riêng; phát hiện có chuỗi gọi bắt đầu từ hàm chết bị E3 FAIL -> Q.
- **Bộ D2** (`infra/d2/`, xem README ở đó): bộ sinh 16 mẫu + `exec_oracle.py` lấy nhãn bằng chạy thật với thư viện mạng giả. Seed 20261212: 20 service, 100 cạnh (65 DEP / 35 NONE), 0 lỗi khi chạy.
- **Chỉ số** (`tier2_agent/eval/metrics.py`, `report.py`): Candidate Recall, Retained Recall, Recall_R, Unsafe Exclusion, Precision_R, NONE trong R, khối lượng Q, câu hỏi bỏ ngỏ; bootstrap theo cụm (trial với D1, service với D2); bảng theo archetype/mẫu. Chấm tách khỏi chạy (`python -m tier2_agent.eval.report`).

**B1 trên D2 (không LLM, số thật từ máy quét):**

| Chỉ số | B1 |
|---|---|
| Candidate Recall | 0,277 (CI95 0,19–0,36) |
| Recall_R | 0,200 |
| Precision_R | 0,650 (7 cạnh NONE sau cờ tính năng tắt lọt vào R) |
| Câu hỏi bỏ ngỏ cho agent | 43 |

Theo mẫu: máy quét bắt đủ env_direct / pg_env / grpc_const (13/13 vào R); 47 cạnh DEP của 8 mẫu cần agent đều chưa có ứng viên. Đây là phần agent phải trả lời.

- Trên D2 không có traffic nên **không có X** (luật X cần xác nhận không có traffic). Unsafe Exclusion đo trên D1.

### 12/12/2026: tên canonical của Istio (phát hiện khi kiểm ngày 0)

- Kiểm trên cụm: 15 scraper N2 mang nhãn `app.kubernetes.io/name=vmagent` (để Tầng 1 nhận diện monitoring). Istio đặt `source_canonical_service` theo nhãn ưu tiên `service.istio.io/canonical-name` > `app.kubernetes.io/name` > `app`, nên **cả 15 scraper hiện là `vmagent`** (15 series, mỗi series khoảng 6 request/phút; `source_principal` vẫn là SA thật).
- Bin chọn **PA1, không đụng cụm**: export gán trial theo service account khi tên canonical không thuộc trial nào; ground truth trong file trial đổi sang tên Istio thấy (`vmagent -> <đích>`; mỗi trial 1 scraper nên không trùng); file GT gốc giữ nguyên. Tầng 2 lấy tên nguồn theo cùng quy tắc (`Workload.canonical`), chấm điểm D1 đổi tên GT qua `--manifests synth.yaml`.
- Manifest render lại giống hệt (đã `cmp`).

### 21/12/2026: chạy trên dữ liệu thật đợt 2

Kết quả và cách đọc: `results/dot2/KET_QUA_DOT2.md`. B1 trên D1: Candidate Recall 1,0; Recall_R 1,0; Unsafe Exclusion 0; A6 -> X 15/15; A7 -> Q 15/15; Q admin 15 (B0: 105); 0 câu hỏi cho agent.
Sửa: ứng viên và chấm điểm khoá theo cặp (nguồn, đích) thay vì (nguồn, đích, giao thức), vì config evidence không biết giao thức.

**Chưa làm:** chạy agent với LLM thật trên D2; nối B2; bảng `tier2_call_sites`/`tier2_evidence` trong orchestration.

### 25/12/2026: đưa Tầng 2 lên dashboard, sinh và kiểm NetworkPolicy, phần còn treo

| Commit | Thay đổi |
|---|---|
| `1686cdb`, `3f9eaf2` | cherry-pick 2 commit đầu của PR #2 (NEEDS_MANUAL_PORT / PORT_CONFLICT, NOISE_ONLY_REVIEW); bỏ `0b382a0`. Chạy lại RQ1: kết quả giống hệt `results/dot2/rq1_tier1.json` |
| `f0df29a` | 3 bảng chỉ thêm `tier2_runs`, `tier2_evidence`, `tier2_call_sites`, ghi duy nhất ở `orchestration/tier2_store.py`; `cli_tier2_import`; API `/tier2/runs`, `/tier2/run`, `/tier2/edge`; trang Tầng 2 mới (R/Q/X, điểm gọi, ứng viên kèm E1–E4, drawer chuỗi gọi + trace công cụ); drawer cạnh Tầng 1 có mục "Tầng 2: đọc mã nguồn" |
| `564941d` | job `tier2` trên dashboard (`cli_tier2_job`): chế độ chỉ quét (không LLM) hoặc có tác nhân (bắt buộc trần token); khoá API lấy từ env của API Server; migration CHECK `run_jobs` giữ nguyên dữ liệu |
| `599f4d1` | `orchestration/policy/`: sinh NetworkPolicy cho quan hệ đã được phép (STRONG / auto-allow / admin duyệt), selector chọn đúng pod của service hoặc NEEDS_MANUAL_SELECTOR, chế độ Istio ambient (cổng 15008, probe 169.254.7.127); Policy Impact Validator (WOULD_BREAK / UNSUPPORTED_BY_EVIDENCE / COVERED, kiểm với MỌI quan hệ trong DB); bảng `policy_impact_reports`; API `/policy/generate`, `/policy-impact-check`, `/policy/reports`; trang "Sinh và kiểm NetworkPolicy"; việc POLICY_* trong hàng đợi; `cli_policy` (mã thoát 1 khi BLOCKED, dùng làm bước CI) |
| `f8b76be` | `infra/scripts/14_config_baseline_compare.py`: LLM (kết quả Oracle) vs regex v1 trên manifest dựng lại. LLM 60/60, 0 thừa; regex nguyên trạng 0/60 (bỏ pod thiếu nhãn sidecar); regex bù nhãn 60/60 nhưng thêm 150 cặp không phân giải được. Kết quả: `results/dot2/config_compare.json` |
| `0f30f54` | `infra/demo_zt/`: cụm kind thứ hai (Cilium/Hubble + Audit Log) với 3 kịch bản Continuity Monitor. Chưa chạy |

Số liệu trên dữ liệu đợt Oracle: sinh cho cả namespace = 56 policy cho 45 quan hệ, Validator Đạt; sinh cho riêng trial-01 thì Validator chặn (default-deny cắt 42 quan hệ của trial khác). Giới hạn: file trial đã bỏ quan hệ nội bộ Online Boutique, nên bộ policy này không áp nguyên trạng cho shared-eval được.

Kiểm thử: tier1 432, orchestration 266, tier2_agent 332, infra 93 (tổng 1.123, đều đạt).

**Còn lại:** Batch Orchestrator tự gọi Tầng 2 sau Tầng 1; nối B2; chạy cụm demo `kltn-zt`; thuật toán lập đợt.
