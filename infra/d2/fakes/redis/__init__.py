"""redis giả cho D2."""
import _probe


class Redis:
    def __init__(self, host="localhost", port=6379, *a, **kw):
        _probe.record("REDIS", host=host, port=int(port))
        self._d = {}

    @classmethod
    def from_url(cls, url, **kw):
        _probe.record("REDIS", address=url)
        obj = cls.__new__(cls)
        obj._d = {}
        return obj

    def get(self, k):
        return self._d.get(k)

    def set(self, k, v, *a, **kw):
        self._d[k] = v
        return True

    def incr(self, k, n=1):
        self._d[k] = int(self._d.get(k, 0)) + n
        return self._d[k]

    def lpush(self, k, *v):
        return len(v)


StrictRedis = Redis


def from_url(url, **kw):
    return Redis.from_url(url, **kw)
