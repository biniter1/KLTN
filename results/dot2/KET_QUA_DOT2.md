# Kết quả đợt dữ liệu 2 (cửa sổ 11–17/12/2026 UTC), chạy 21/12/2026

Dữ liệu: `infra/trial_data_dot2/` (export trên VM 21/12, `--end-time 2026-12-17T23:59:59Z`, log `export_dot2.log`,
nguồn gốc `provenance_dot2.txt`). 15 trial × 10 cạnh có nhãn; 138 series trước khi tách, 7 series/trial;
79 config evidence trước khi tách, 4/trial; 15/15 trial có series N2 dưới tên `vmagent`.

## RQ1: Tầng 1 so với baseline (`python -m tier1.eval_synth`, file `rq1_tier1.json`)

| Phương pháp | DEP tới tay admin | DEP tự cho phép | NONE tự cho phép | Admin phải duyệt |
|---|---|---|---|---|
| Tầng 1 | 75/90 = 83% [74–90%] | 30/90 = 33% [24–44%] | 0/30 = 0% [0–11%] | 90 |
| B1 (có traffic = cho phép) | 60/90 = 67% [56–76%] | 60/90 = 67% | 15/30 = 50% [33–67%] | 0 |
| B2 (ngưỡng chặt) | 30/90 = 33% [24–44%] | 30/90 = 33% | 0/30 = 0% | 0 |

McNemar theo cạnh: Tầng 1 vs B1, DEP tới tay admin 15 vs 0 (p = 6,1e-05), NONE tự cho phép 0 vs 15 (p = 6,1e-05);
Tầng 1 vs B2, DEP tới tay admin 45 vs 0 (p = 5,7e-14).
Tầng 1 bỏ sót đúng 15 cạnh A5 (code, không traffic, không config); A4 (chỉ config) tới tay admin 15/15.

## RQ2: Tầng 2 v2, B0 / B1 (không LLM), file `tier2_dry/report.json`

| Chỉ số | B0 (chỉ Tầng 1) | B1 (+ quét tĩnh + E1–E4 + luật) |
|---|---|---|
| Candidate Recall (DEP) | 0,833 | **1,000** |
| Recall_R (DEP tự đề xuất cho phép) | 0,333 | **1,000** |
| Unsafe Exclusion Rate | 0 | **0** |
| NONE trong R | 0 | 0 |
| Khối lượng Q admin phải xem | 105 | **15** |
| Câu hỏi để lại cho agent | 0 | 0 |

Theo archetype ở B1: A1–A5 R (90/90, gồm **A5 15/15**); A6 X 15/15 (code chết + không traffic);
A7 Q 15/15 (cờ `traffic_contradicts_code`: có traffic lạc nhưng code nằm trong module không được import);
N1/N2 R. Khoảng tin cậy bootstrap theo trial bằng 0 độ rộng vì 15 trial cho kết quả giống hệt nhau.

Đọc kết quả cho đúng:
- D1 dễ với máy quét (đã thừa nhận trước ở TIER2_AGENT_V2.md mục 9.3): mọi điểm gọi phân giải được, agent không có câu hỏi nào.
  Giá trị của agent đo trên D2.
- B0 coi chỉ OBSERVED_STRONG là R nên N2 (monitoring, Tầng 1 tự cho phép) nằm ở Q; khác cách đếm "tự cho phép" của eval_synth.

## Sửa trong lúc chấm (21/12)
- Config evidence không biết giao thức (Tầng 1 ghi TCP) trong khi code là GRPC: Tầng 2 trước đó tách thành 2 ứng viên
  (sinh 23 "ứng viên ngoài GT" và câu hỏi EDGE_CHECK thừa). Đã đổi khoá ứng viên và khoá chấm điểm sang **cặp (nguồn, đích)**,
  giống `pair_key` của Tầng 1 và ground truth; giao thức lấy theo code/traffic, config chỉ là tạm. Sau sửa: 0 ngoài GT,
  B0 Candidate Recall 0,833 khớp với Tầng 1 tới tay admin 75/90 của eval_synth.
