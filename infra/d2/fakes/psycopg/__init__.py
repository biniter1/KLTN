"""psycopg giả cho D2."""
import _probe


class _Cursor:
    def execute(self, *a, **kw):
        return None

    def fetchall(self):
        return []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Conn:
    def cursor(self):
        return _Cursor()

    def execute(self, *a, **kw):
        return _Cursor()

    def commit(self):
        return None

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def connect(conninfo="", host=None, port=None, **kw):
    if conninfo:
        _probe.record("POSTGRES", address=conninfo)
    else:
        _probe.record("POSTGRES", host=host, port=int(port) if port else 5432)
    return _Conn()
