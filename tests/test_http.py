import requests

from ifrsflow.http import HttpClient, retry_after


def _response(status, headers=None):
    resp = requests.Response()
    resp.status_code = status
    resp.headers.update(headers or {})
    return resp


def test_retry_after_reads_seconds_and_caps_them():
    assert retry_after(_response(429, {"Retry-After": "5"})) == 5
    assert retry_after(_response(429, {"Retry-After": "3600"})) == 60
    assert retry_after(_response(429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})) is None
    assert retry_after(_response(429)) is None


def test_get_waits_as_long_as_retry_after_asks(monkeypatch):
    replies = [_response(429, {"Retry-After": "7"}), _response(200)]

    class Session:
        def get(self, *args, **kwargs):
            return replies.pop(0)

    sleeps = []
    monkeypatch.setattr("ifrsflow.http.time.sleep", sleeps.append)
    resp = HttpClient(session=Session()).get("https://filings.xbrl.org/api")
    assert resp.status_code == 200
    assert 7 in sleeps
