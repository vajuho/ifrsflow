from __future__ import annotations

import pytest
import requests

from ifrsflow.http import (
    ConfigError,
    HttpClient,
    SlowServerError,
    UnreachableError,
    retry_after,
    sec_user_agent,
)


def response(status, headers=None):
    resp = requests.Response()
    resp.status_code = status
    resp.headers.update(headers or {})
    return resp


def test_retry_after_reads_seconds_and_caps_them():
    assert retry_after(response(429, {"Retry-After": "5"})) == 5
    assert retry_after(response(429, {"Retry-After": "3600"})) == 60
    assert retry_after(response(429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})) is None
    assert retry_after(response(429)) is None


def test_get_waits_as_long_as_retry_after_asks(monkeypatch):
    replies = [response(429, {"Retry-After": "7"}), response(200)]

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
    session = Recorder(*[response(200)] * 4)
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
    assert HttpClient(session=Recorder(cut, response(200))).get("https://x.test").status_code == 200
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        HttpClient(session=Recorder(cut, response(200))).get("https://x.test", retries=0)


# Time that passes only when the code sleeps or a request takes some
class Clock:
    def __init__(self, monkeypatch):
        self.now = 1000.0
        monkeypatch.setattr("ifrsflow.http.time.monotonic", lambda: self.now)
        monkeypatch.setattr("ifrsflow.http.time.sleep", self.pass_time)

    def pass_time(self, seconds):
        self.now += seconds


# A server that needs `needed` seconds to set up a connection
class SlowSession:
    def __init__(self, clock, needed):
        self.clock, self.needed, self.limits = clock, needed, []

    def get(self, url, params=None, headers=None, timeout=None):
        self.limits.append(timeout[0])
        self.clock.pass_time(min(self.needed, timeout[0]))
        if self.needed > timeout[0]:
            raise requests.ReadTimeout("Read timed out.")
        return response(200)


def test_a_slow_server_gets_more_time(monkeypatch):
    # filings.xbrl.org needed 27-60 seconds on 30 December 2026; 10 made it look down
    session = SlowSession(Clock(monkeypatch), needed=60)
    assert HttpClient(session=session).get("https://filings.xbrl.org/x").status_code == 200
    assert session.limits == [10, 90]


def test_waiting_ends_after_three_minutes_and_says_why(monkeypatch):
    clock = Clock(monkeypatch)
    http = HttpClient(session=SlowSession(clock, needed=1000))
    with pytest.raises(SlowServerError, match="filings.xbrl.org is very slow") as exc:
        http.get("https://filings.xbrl.org/x")
    assert isinstance(exc.value, requests.Timeout)  # still counts as down
    assert 170 <= clock.now - 1000 <= 185
    before = clock.now
    with pytest.raises(SlowServerError):  # the next company in a list does not wait again
        http.get("https://filings.xbrl.org/y")
    assert clock.now - before < 15


def test_an_unreachable_server_fails_sooner(monkeypatch):
    clock = Clock(monkeypatch)
    session = Recorder(*[requests.ConnectTimeout("no route")] * 2)
    with pytest.raises(UnreachableError, match="could not reach filings.xbrl.org"):
        HttpClient(session=session).get("https://filings.xbrl.org/x")
    assert session.replies == [] and clock.now - 1000 < 5


def test_a_connection_broken_off_is_a_busy_server(monkeypatch):
    Clock(monkeypatch)
    broken = requests.exceptions.SSLError("UNEXPECTED_EOF_WHILE_READING")
    session = Recorder(*[broken] * 5, response(200))
    assert HttpClient(session=session).get("https://filings.xbrl.org/x").status_code == 200
    untrusted = requests.exceptions.SSLError("CERTIFICATE_VERIFY_FAILED")
    with pytest.raises(UnreachableError):
        HttpClient(session=Recorder(untrusted, untrusted)).get("https://filings.xbrl.org/x")


def test_a_single_quick_try(monkeypatch):
    clock = Clock(monkeypatch)
    with pytest.raises(SlowServerError):
        HttpClient(session=SlowSession(clock, needed=60)).get(
            "https://filings.xbrl.org/x", retries=0, timeout=(5, 15))
    assert clock.now - 1000 == 5
