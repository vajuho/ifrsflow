from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import urlparse

import requests
from dotenv import find_dotenv, load_dotenv
from urllib3.exceptions import ProtocolError, ReadTimeoutError

GENERIC_USER_AGENT = "ifrsflow/0.1 (python-requests)"
SEC_HOSTS = {"www.sec.gov", "data.sec.gov"}
MIN_INTERVAL = {"www.sec.gov": 0.15, "data.sec.gov": 0.15}  # seconds
DEFAULT_MIN_INTERVAL = 0.2
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_RETRY_AFTER = 60.0  # seconds
# On a bad day filings.xbrl.org accepts a connection at once, but needs up to a minute to set up the
# encryption, or breaks off after five seconds. A server that was reached but is slow gets more time
# for each try, and PATIENCE for all of them together.
SLOW_TIMEOUT = 90.0  # seconds
PATIENCE = 180.0  # seconds
MAX_DELAY = 10.0  # seconds between two tries
UNREACHABLE_RETRIES = 1  # each try can take 10 seconds for every address of the server


class ConfigError(RuntimeError):
    pass


# The server was reached, but it did not answer in time or broke off the connection
class SlowServerError(requests.Timeout):
    pass


class UnreachableError(requests.ConnectionError):
    pass


def is_not_found(exc: requests.HTTPError) -> bool:
    return exc.response is not None and exc.response.status_code == 404


# The nearest .env, from the current folder upwards
def load_env() -> None:
    load_dotenv(find_dotenv(usecwd=True))


def sec_user_agent() -> str:
    load_env()
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua or "example.com" in ua:
        problem = "still has the example value" if ua else "is not set"
        raise ConfigError(
            f"SEC_USER_AGENT {problem}. SEC asks automated clients for a name and email: "
            "copy .env.example to .env and put yours in it. European companies can be "
            "fetched without it.")
    if not ua.isascii():
        raise ConfigError("SEC_USER_AGENT may only have the letters a-z (write Lukasz, not Łukasz)")
    return ua


# Only seconds are read. The header can also have a date, which gives None.
def retry_after(resp: requests.Response) -> float | None:
    value = resp.headers.get("Retry-After", "").strip()
    if not value.isdigit():
        return None
    return min(float(value), MAX_RETRY_AFTER)


# True if the server was reached before the request failed
def _is_slow(exc: requests.RequestException) -> bool:
    if isinstance(exc, requests.exceptions.SSLError):
        return "CERTIFICATE" not in str(exc)  # a bad certificate does not get better
    cause = exc.args[0] if exc.args else None
    return (isinstance(exc, requests.ReadTimeout)
            or isinstance(cause, (ReadTimeoutError, ProtocolError)))


class HttpClient:
    def __init__(self, session: requests.Session | None = None, retries: int = 3,
                 timeout: tuple[float, float] = (10.0, 60.0)) -> None:
        self.session = session or requests.Session()
        self.retries = retries
        self.timeout = timeout  # seconds to connect (to each address), and to answer
        self._slow_hosts: set[str] = set()
        self._given_up: set[str] = set()  # a list of companies waits for a dead site once
        self._last_request: dict[str, float] = {}

    def _headers(self, host: str) -> dict[str, str]:
        ua = sec_user_agent() if host in SEC_HOSTS else GENERIC_USER_AGENT
        return {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}

    def _throttle(self, host: str) -> None:
        interval = MIN_INTERVAL.get(host, DEFAULT_MIN_INTERVAL)
        wait = self._last_request.get(host, 0.0) + interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request[host] = time.monotonic()

    def _give_up(self, host: str, retries: int) -> None:
        if retries:  # one quick try proves nothing
            self._given_up.add(host)

    def get(self, url: str, params: dict | None = None, retries: int | None = None,
            timeout: tuple[float, float] | None = None) -> requests.Response:
        host = urlparse(url).netloc
        if retries is None:
            retries = 0 if host in self._given_up else self.retries
        start = time.monotonic()
        attempt = 0
        while True:
            self._throttle(host)
            delay = min(2 ** attempt, MAX_DELAY)
            limits = timeout or self.timeout
            if retries and host in self._slow_hosts:
                left = max(PATIENCE - (time.monotonic() - start), 1)
                limits = (min(SLOW_TIMEOUT, left),) * 2
            try:
                resp = self.session.get(url, params=params, headers=self._headers(host),
                                        timeout=limits)
            except requests.exceptions.ChunkedEncodingError:  # cut off midway
                if attempt >= retries:
                    raise
            except (requests.ConnectionError, requests.Timeout) as exc:
                if _is_slow(exc):
                    self._slow_hosts.add(host)
                    waited = time.monotonic() - start
                    if not retries or waited + delay >= PATIENCE:
                        self._give_up(host, retries)
                        raise SlowServerError(
                            f"{host} is very slow or overloaded: no answer in {waited:.0f} "
                            "seconds. Try again later", request=exc.request) from None
                elif attempt >= min(retries, UNREACHABLE_RETRIES):
                    self._give_up(host, retries)
                    raise UnreachableError(
                        f"could not reach {host}; the site may be down, or check your internet "
                        "connection. Try again later", request=exc.request) from None
            else:
                self._given_up.discard(host)
                if resp.status_code not in RETRY_STATUSES or attempt >= retries:
                    resp.raise_for_status()
                    return resp
                delay = retry_after(resp) or delay
            time.sleep(delay)
            attempt += 1

    def get_json(self, url: str, params: dict | None = None, retries: int | None = None,
                 timeout: tuple[float, float] | None = None) -> Any:
        return self.get(url, params=params, retries=retries, timeout=timeout).json()


_default: HttpClient | None = None


def default_client() -> HttpClient:
    global _default
    if _default is None:
        _default = HttpClient()
    return _default
