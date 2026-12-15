"""HTTP client with per-host rate limiting and retries.

SEC requires a User-Agent with contact details (SEC_USER_AGENT in .env) and
allows at most 10 requests per second. Other hosts get a generic client name,
so personal contact details are only ever sent to SEC.
"""
from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv

GENERIC_USER_AGENT = "ifrsflow/0.1 (python-requests)"
SEC_HOSTS = {"www.sec.gov", "data.sec.gov"}
MIN_INTERVAL = {"www.sec.gov": 0.15, "data.sec.gov": 0.15}  # seconds
DEFAULT_MIN_INTERVAL = 0.2
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_RETRY_AFTER = 60.0  # seconds


class ConfigError(RuntimeError):
    pass


def sec_user_agent() -> str:
    load_dotenv()
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua or "example.com" in ua:
        raise ConfigError(
            "SEC_USER_AGENT is not set. Copy .env.example to .env and put your "
            "name and email in it (SEC requires this)."
        )
    return ua


def retry_after(resp: requests.Response) -> float | None:
    """Seconds asked for in a Retry-After header, capped at MAX_RETRY_AFTER.
    Only the delta-seconds form is read; an HTTP date gives None."""
    value = resp.headers.get("Retry-After", "").strip()
    if not value.isdigit():
        return None
    return min(float(value), MAX_RETRY_AFTER)


class HttpClient:
    def __init__(self, session: requests.Session | None = None, retries: int = 3,
                 timeout: float = 60.0) -> None:
        self.session = session or requests.Session()
        self.retries = retries
        self.timeout = timeout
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

    def get(self, url: str, params: dict | None = None) -> requests.Response:
        host = urlparse(url).netloc
        attempt = 0
        while True:
            self._throttle(host)
            delay = 2 ** attempt
            try:
                resp = self.session.get(url, params=params, headers=self._headers(host),
                                        timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout):
                if attempt >= self.retries:
                    raise
            else:
                if resp.status_code not in RETRY_STATUSES or attempt >= self.retries:
                    resp.raise_for_status()
                    return resp
                delay = retry_after(resp) or delay
            time.sleep(delay)
            attempt += 1

    def get_json(self, url: str, params: dict | None = None) -> Any:
        return self.get(url, params=params).json()


_default: HttpClient | None = None


def default_client() -> HttpClient:
    global _default
    if _default is None:
        _default = HttpClient()
    return _default
