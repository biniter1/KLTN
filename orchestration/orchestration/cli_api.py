"""Chạy API Server (tiến trình dài hạn):

    export GITHUB_TOKEN="..."     # tuỳ chọn — không có thì GitHub giới hạn 60 request/giờ
    python -m orchestration.cli_api --db ../kltn.sqlite3 --port 8080
    # mở http://localhost:8080/ui/  (dashboard; job runner chạy cùng tiến trình này)
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path


def main(argv=None) -> None:  # pragma: no cover - khởi động uvicorn thật
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", default="kltn.sqlite3")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--no-github", action="store_true", help="gatekeeper trả rỗng thay vì gọi GitHub")
    p.add_argument("--data-dir", default=None, help="nơi lưu snapshot + log job (mặc định <thư mục DB>/kltn_data)")
    p.add_argument("--pod-inventory", nargs="*", default=[],
                   help="danh sách pod cho Policy Impact Validator (kubectl get pods -A -o json, hoặc manifest)")
    p.add_argument("--pod-inventory-namespace", default="default", help="namespace mặc định cho manifest thiếu namespace")
    args = p.parse_args(argv)
    if args.pod_inventory:
        os.environ["KLTN_POD_INVENTORY"] = os.pathsep.join(str(Path(x).resolve()) for x in args.pod_inventory)
    os.environ["KLTN_POD_INVENTORY_NS"] = args.pod_inventory_namespace
    os.environ["KLTN_DB"] = args.db
    if args.data_dir:
        os.environ["KLTN_DATA_DIR"] = args.data_dir
    if args.no_github:
        os.environ["KLTN_PR_SOURCE"] = "none"

    import uvicorn

    from .api.app import create_app, settings_from_env

    uvicorn.run(create_app(settings_from_env()), host=args.host, port=args.port)


if __name__ == "__main__":  # pragma: no cover
    main()
