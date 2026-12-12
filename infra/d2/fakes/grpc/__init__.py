"""grpc giả cho D2: ghi khi tạo channel (giống cách máy quét chọn điểm gọi)."""
import _probe


class _Channel:
    def __init__(self, target):
        self.target = target

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def unary_unary(self, method, *a, **kw):
        return lambda request=None, **k: b""

    def close(self):
        return None


def insecure_channel(target, *a, **kw):
    _probe.record("GRPC", address=target)
    return _Channel(target)


def secure_channel(target, *a, **kw):
    _probe.record("GRPC", address=target)
    return _Channel(target)
