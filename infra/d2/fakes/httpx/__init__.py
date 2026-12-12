"""httpx giả cho D2."""
import _probe


class Response:
    status_code = 200

    def json(self):
        return {}

    def raise_for_status(self):
        return None


def request(method, url, **kw):
    _probe.record("HTTP", address=str(url))
    return Response()


def get(url, **kw):
    return request("GET", url, **kw)


def post(url, **kw):
    return request("POST", url, **kw)


class Client:
    def __init__(self, base_url="", **kw):
        self.base_url = str(base_url)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def _url(self, url):
        url = str(url)
        return url if "://" in url else self.base_url.rstrip("/") + "/" + url.lstrip("/")

    def request(self, method, url, **kw):
        return request(method, self._url(url), **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)
