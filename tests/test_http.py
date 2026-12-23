import pytest
import requests

from ifrsflow.http import ConfigError, HttpClient, retry_after, sec_user_agent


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


class Recorder:
    def __init__(self, *replies):
        self.replies, self.agents = list(replies), []

    def get(self, url, params=None, headers=None, timeout=None):
        self.agents.append(headers["User-Agent"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def no_env(monkeypatch):
    monkeypatch.setattr("ifrsflow.http.load_env", lambda: None)
    monkeypatch.setattr("ifrsflow.http.time.sleep", lambda s: None)
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)


def test_contact_details_are_sent_to_sec_only(no_env, monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Jane Doe jane@doe.test")
    session = Recorder(*[_response(200)] * 4)
    http = HttpClient(session=session)
    for url in ("https://data.sec.gov/x", "https://filings.xbrl.org/x", "https://api.gleif.org/x",
                "https://eodhd.com/api/x"):
        http.get(url)
    assert ["jane@doe.test" in agent for agent in session.agents] == [True, False, False, False]


def test_sec_contact_must_be_set(no_env, monkeypatch):
    with pytest.raises(ConfigError, match="is not set"):
        sec_user_agent()
    monkeypatch.setenv("SEC_USER_AGENT", "Your Name your.email@example.com")
    with pytest.raises(ConfigError, match="example value"):
        sec_user_agent()
    monkeypatch.setenv("SEC_USER_AGENT", "Łukasz l@l.test")
    with pytest.raises(ConfigError, match="a-z"):
        sec_user_agent()


def test_a_download_cut_off_midway_is_tried_again(no_env):
    cut = requests.exceptions.ChunkedEncodingError("incomplete")
    assert HttpClient(session=Recorder(cut, _response(200))).get("https://x.test").status_code == 200
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        HttpClient(session=Recorder(cut, _response(200))).get("https://x.test", retries=0)
