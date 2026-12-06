"""requests session with retry/backoff on 5xx, connection errors and 429 (adapted from investr_data/factor_db)."""
from __future__ import annotations

import logging
import time

import requests

log = logging.getLogger(__name__)

UA = "kalshi-data/0.1"


class RateLimited(Exception):
    pass


_session: requests.Session | None = None


def session() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update({"User-Agent": UA, "Accept": "application/json"})
    return _session


def _retry_after(r: requests.Response, default: float) -> float:
    try:
        return max(float(r.headers.get("Retry-After", default)), 0.5)
    except ValueError:
        return default


def get(url: str, *, params=None, headers=None, timeout=30, tries=5, sleep=time.sleep) -> requests.Response:
    """GET with retries. 429s back off (honoring Retry-After) and raise RateLimited after `tries`."""
    last: Exception | None = None
    for i in range(tries):
        wait = 2 ** i
        try:
            r = session().get(url, params=params, timeout=timeout, **({'headers': headers} if headers else {}))
        except requests.RequestException as e:
            last = e
        else:
            if r.status_code == 429:
                last = RateLimited(url)
                wait = _retry_after(r, wait)
            elif r.status_code < 500:
                r.raise_for_status()
                return r
            else:
                last = requests.HTTPError(f"{r.status_code} for {url}")
        if i < tries - 1:
            log.warning("retrying %s in %.1fs (%s)", url, wait, last)
            sleep(wait)
    raise last  # type: ignore[misc]
