"""requests giả cho D2: ghi địa chỉ, không mở kết nối."""
import _probe


class Response:
    status_code = 200
    text = "{}"

    def json(self):
        return {}

    def raise_for_status(self):
        return None


def request(method, url, **kw):
    _probe.record("HTTP", address=url)
    return Response()


def get(url, **kw):
    return request("GET", url, **kw)


def post(url, **kw):
    return request("POST", url, **kw)


def put(url, **kw):
    return request("PUT", url, **kw)


def delete(url, **kw):
    return request("DELETE", url, **kw)


class Session:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def request(self, method, url, **kw):
        return request(method, url, **kw)

    def get(self, url, **kw):
        return request("GET", url, **kw)

    def post(self, url, **kw):
        return request("POST", url, **kw)

    def close(self):
        return None
