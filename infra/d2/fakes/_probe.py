"""Ghi lại mọi lần mở kết nối mạng trong lúc chạy code D2 (nhãn D2 lấy bằng chạy thật).

Các module giả (requests, httpx, grpc, redis, psycopg) và `socket.create_connection` đã vá
đều gọi `record(...)`. KHÔNG có kết nối thật nào được mở. Vị trí (file, dòng) là khung stack
đầu tiên nằm trong thư mục source của service (D2_SERVICE_ROOT), tức chính dòng gọi mạng.
"""

import os
import sys

EVENTS = []


def _caller():
    root = os.environ.get("D2_SERVICE_ROOT", "")
    f = sys._getframe(2)
    while f is not None:
        fn = os.path.abspath(f.f_code.co_filename)
        if root and fn.startswith(root + os.sep):
            return os.path.relpath(fn, root).replace(os.sep, "/"), f.f_lineno
        f = f.f_back
    return None, None


def record(kind, address=None, host=None, port=None):
    file, line = _caller()
    EVENTS.append({"kind": kind, "address": address, "host": host, "port": port, "file": file, "line": line})
