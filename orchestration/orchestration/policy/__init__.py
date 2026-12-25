"""Migration Planner, phần sinh NetworkPolicy + Policy Impact Validator
(MIGRATION_PLANNER_DESIGN.md mục 1, báo cáo mục 3.10).

  inventory.py  danh sách pod (nhãn, service account) để dịch selector <-> canonical_service
  generator.py  quan hệ đã được phép -> NetworkPolicy YAML (mặc định chặn + cho phép từng cặp)
  impact.py     1 bộ NetworkPolicy bất kỳ -> Impact Report (WOULD_BREAK / UNSUPPORTED / COVERED)
  store.py      nơi DUY NHẤT ghi bảng policy_impact_reports

Công cụ chỉ sinh và kiểm YAML; không áp vào cụm (người quản trị áp, mục 3.3)."""
