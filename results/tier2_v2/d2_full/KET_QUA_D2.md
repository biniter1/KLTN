# Tầng 2 v2 trên D2: agent thật (gpt-4.1-2025-04-14), 43 câu hỏi × 3 lần, chạy 21/12/2026

D2: `infra/d2`, seed 20261212, 20 service, 100 cạnh (65 DEP / 35 NONE), nhãn bằng chạy thật (`exec_oracle.py`).
Không có traffic -> không có X (luật X cần xác nhận không traffic). Câu trả lời: `all/answers_rep{1,2,3}.jsonl`;
log chạy: `run_log.txt`.

## Chi phí
1.912.025 token vào + 77.065 token ra cho 129 lượt trả lời (43 × 3) ≈ **4,44 USD** theo giá niêm yết
(2 USD / 8 USD mỗi 1M token); tiền thực trừ có thể thấp hơn nhờ cache prompt. Trung bình ~14,8 nghìn token vào,
5,8 lời gọi tool mỗi câu. 0 câu lỗi API.

## Kết quả chính (chấm lại 22/12 bằng bộ kiểm đã sửa, CÙNG câu trả lời, không gọi LLM thêm)

| Cấu hình | Candidate Recall | Recall_R | Precision_R (DEP) | NONE trong R | Q admin | Câu hỏi bỏ ngỏ |
|---|---|---|---|---|---|---|
| B1 (chỉ máy quét) | 0,277 [0,19–0,36] | 0,200 | 0,650 | 7 | 24 | 43 |
| B3 (agent, tắt E3) | 0,92–0,95 | 0,92–0,95 | 0,69 | 27–28 | 0 | 1–2 |
| **B4 (agent + E1–E4)** | **0,92–0,95** | **0,85–0,88** | **0,89** | **7** | 25–26 | 1–2 |

Khoảng tin cậy 95% bootstrap theo service (B4 lần 1): Candidate Recall [0,86–1,00], Recall_R [0,79–0,94], Precision_R [0,83–0,95].
Unsafe Exclusion = 0 ở mọi cấu hình. 7 cạnh NONE trong R ở B1 và B4 đều là **mẫu `flag_off` do máy quét đưa vào**
(code gọi mạng sau cờ tính năng tắt trong config.yaml; phân tích tĩnh không đánh giá được cờ). Agent không thêm cạnh NONE nào vào R.

## Agent có trung thực không
- 133 phát hiện CALLS qua 3 lần: 129 đúng là cạnh DEP; 4 là cạnh NONE (mẫu `dead_caller`: helper dùng chung bị gọi tới
  đích khác chỉ từ 1 hàm không ai gọi). **Cả 4 bị E3 bác** (chuỗi bắt đầu từ hàm không chạy được) -> Q, không vào R.
- **0 trích dẫn bịa** (E1 FAIL = 0 sau sửa bộ kiểm).
- Độ ổn định: 40/43 câu cho cùng tập đích ở cả 3 lần. 3 câu lệch: 2 lần agent thêm đích từ hàm chết (bị E3 bác),
  1 lần agent nộp NO_CALL cho cạnh cuối quý (bỏ sót).
- B3 vs B4 cho thấy giá trị của kiểm chuỗi gọi (E3): tắt E3 thì 20 cạnh NONE (code chết, plugin không chọn, module không import)
  vào R; Precision_R giảm từ 0,89 xuống 0,69.

## Theo mẫu (B4, lần 1)
Agent giải được: client_class 7/7, registry 10/10, retry_wrapped 9/9, factory_redis 4/4, yaml_config 3/3, wrapper_chain 6/9,
quarter_end 4/5. Còn thiếu: 3 cạnh wrapper_chain (helper dùng chung tới nhiều đích, agent chỉ liệt kê một phần) và 1 quarter_end
(agent nộp NO_CALL). dynamic_plugin 5/5 ở Q, không vào R (E3 UNKNOWN do import động): đúng thiết kế, vì plugin không được chọn
(plugin_unused, NONE) cũng nằm ở Q và phân tích tĩnh không phân biệt được hai cái.

## Sửa bộ kiểm sau khi đọc câu trả lời thật (phải ghi rõ trong báo cáo)
Bộ kiểm được sửa SAU khi xem câu trả lời của lần chạy này, nên có nguy cơ "chỉnh theo dữ liệu kiểm thử". Các sửa đổi đều là
lỗi tổng quát của bộ kiểm (agent đúng, bộ kiểm bác nhầm), không có luật nào gắn với câu trả lời cụ thể, có test riêng:
1. E1 chỉ tìm trích dẫn trong file .py -> nay đọc cả file config văn bản (config.yaml...) trong source của service.
2. E1 không bỏ tiền tố số dòng `   12| ` mà agent chép từ output read_file -> nay bỏ tiền tố, nội dung vẫn phải khớp nguyên văn.
3. E2 chỉ chấp nhận wrapper 1 tầng -> nay tối đa 4 tầng theo đồ thị gọi tĩnh; E3 nhận chuỗi kết thúc ở điểm gọi mạng thật.
4. E4 chỉ xét bước cuối của đường đi địa chỉ -> nay xét mọi bước (hằng địa chỉ trải nhiều dòng như dict, YAML host/port).

Số TRƯỚC khi sửa (đúng output Bin nhận, đã tái lập lại 1:1 bằng commit 94af7f1):
B4 Recall_R 0,708 / 0,738 / 0,723; Precision_R 0,868 / 0,873 / 0,870; NONE trong R 7; E1 FAIL 8 / 5 / 6.
Báo cáo trình bày CẢ HAI bộ số.

## Lần chạy xác nhận độc lập (21/12, sau khi đóng băng bộ kiểm)
Bộ kiểm đóng băng ở commit f0dcef4 (push 21/12 trước lần chạy này). Chạy agent thêm 1 lần mới, prompt không đổi
(`results/tier2_v2/d2_confirm/`), 43/43 câu nộp được, 634.445 token vào + 26.169 token ra (~1,48 USD giá niêm yết).
Chấm bằng bộ kiểm đã đóng băng:

| Cấu hình | Candidate Recall | Recall_R | Precision_R | NONE trong R | Q admin | Câu hỏi bỏ ngỏ |
|---|---|---|---|---|---|---|
| B4 (xác nhận) | 0,938 [0,86–1,00] | **0,862** [0,79–0,94] | **0,889** [0,83–0,95] | 7 | 26 | 2 |
| B3 (xác nhận) | 0,938 | 0,938 | 0,685 | 28 | 0 | 1 |

Khớp với 3 lần chấm lại (Recall_R 0,85–0,88; Precision_R 0,89): việc sửa bộ kiểm không phải là khớp theo dữ liệu cũ.
Ghi chú: bảng Bin chạy trên máy cho Recall_R 0,754 vì máy Bin chưa `git pull` bản bộ kiểm f0dcef4 trước khi chạy
(kết quả khi chạy được chấm bằng bộ kiểm cũ); số trong bảng trên là chấm lại bằng đúng bản đóng băng.
