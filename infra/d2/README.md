# Bộ D2: code khó, chạy offline (TIER2_AGENT_V2.md mục 9.3)

Mục đích: đo agent trên những điểm gọi mà máy quét tĩnh không tự phân giải được đích.
Không cần cụm, không cần mạng.

```bash
cd infra/d2
python3 gen_d2.py --out build/d2            # sinh 20 service (seed cố định 20261212)
python3 exec_oracle.py --d2 build/d2        # nhãn bằng CHẠY THẬT -> build/d2/ground_truth.json
```

- `gen_d2.py`: mỗi service ghép 4–5 mẫu (danh sách mẫu ở đầu file). `design.json` chỉ ghi ý định
  để chia bảng theo mẫu, **không** phải nhãn.
- `exec_oracle.py`: chạy mọi job/route đã đăng ký của từng service trong tiến trình con riêng, với
  thư viện mạng giả trong `fakes/` (ghi địa chỉ, không mở kết nối), dưới 3 ngày giả (thường / cuối
  tháng / cuối quý). Cặp có kết nối = DEP; mẫu âm không có kết nối = NONE; lệch ý định -> dừng báo lỗi.
  Phân tích địa chỉ viết riêng, không dùng code tier2.
- Thư mục `build/` không commit: sinh lại được, tất định theo seed.

Seed 20261212 (10/12): 20 service, 100 cạnh (65 DEP, 35 NONE), 0 lỗi khi chạy điểm vào.
Máy quét (B1): 43 điểm gọi chưa phân giải -> câu hỏi cho agent; Candidate Recall 0,277.
