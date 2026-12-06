"""Read-only client for Kalshi's public REST API (no API key).

    from kdata.client import Client
    c = Client()
    c.cutoff()                                   # historical cutoff timestamps
    for m in c.markets(series_ticker="KXWTIMAX", status="open"): ...
    c.orderbooks(["TICKER-A", "TICKER-B"])       # batched 100 per call

Kalshi now sends prices as fixed-point dollar strings ("0.9700") and sizes/counts as
fixed-point strings ("125.00"). `parse_record` turns every `*_dollars` and `*_fp` field
into a float so the rest of the pipeline never sees strings or integer cents.

Environment: KALSHI_BASE_URL (default the production v2 API), KALSHI_RPS (default 5).
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Iterable, Iterator

import requests

from . import http

log = logging.getLogger(__name__)

DEFAULT_BASE = "https://api.elections.kalshi.com/trade-api/v2"
MAX_PAGE = 1000          # GET /markets, /historical/markets
MAX_ORDERBOOKS = 100     # GET /markets/orderbooks


def to_float(v):
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_record(rec: dict) -> dict:
    """Flat copy of an API object: *_dollars / *_fp -> float, nested lists/dicts -> JSON text."""
    out = {}
    for k, v in rec.items():
        if k.endswith("_dollars") or k.endswith("_fp"):
            out[k] = to_float(v)
        elif isinstance(v, (list, dict)):
            out[k] = json.dumps(v, sort_keys=True)
        else:
            out[k] = v
    return out


class Client:
    def __init__(self, base_url: str | None = None, rps: float | None = None, get=http.get, clock=time.monotonic,
                 sleep=time.sleep):
        self.base = (base_url or os.environ.get("KALSHI_BASE_URL") or DEFAULT_BASE).rstrip("/")
        self.min_interval = 1.0 / float(rps or os.environ.get("KALSHI_RPS") or 5)
        self._get = get
        self._clock = clock
        self._sleep = sleep
        self._last = None
        self.calls = 0

    # ---- transport ----

    def _throttle(self) -> None:
        if self._last is not None:
            wait = self.min_interval - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
        self._last = self._clock()

    def get(self, path: str, params: dict | None = None) -> dict:
        self._throttle()
        self.calls += 1
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        return self._get(f"{self.base}/{path.lstrip('/')}", params=clean).json()

    def paginate(self, path: str, key: str, params: dict | None = None, limit: int | None = MAX_PAGE,
                 max_pages: int | None = None) -> Iterator[dict]:
        """Yield items under `key`, following `cursor` until it comes back empty."""
        params = dict(params or {})
        if limit and "limit" not in params:
            params["limit"] = limit
        pages = 0
        while True:
            body = self.get(path, params)
            yield from body.get(key) or []
            pages += 1
            cursor = body.get("cursor")
            if not cursor or (max_pages and pages >= max_pages):
                return
            params["cursor"] = cursor

    # ---- endpoints ----

    def cutoff(self) -> dict:
        return self.get("historical/cutoff")

    def series(self, **params) -> list[dict]:
        body = self.get("series", params)
        return body.get("series") or []

    def events(self, max_pages: int | None = None, **params) -> Iterator[dict]:
        return self.paginate("events", "events", params, limit=200, max_pages=max_pages)

    def markets(self, max_pages: int | None = None, **params) -> Iterator[dict]:
        return self.paginate("markets", "markets", params, max_pages=max_pages)

    def historical_markets(self, max_pages: int | None = None, **params) -> Iterator[dict]:
        return self.paginate("historical/markets", "markets", params, max_pages=max_pages)

    def orderbook(self, ticker: str, depth: int | None = None) -> dict:
        return self.get(f"markets/{ticker}/orderbook", {"depth": depth})

    def orderbooks(self, tickers: Iterable[str], batch: int = MAX_ORDERBOOKS) -> list[dict]:
        """Books for many tickers. `tickers` goes as a repeated query key (tickers=A&tickers=B); a batch the API
        rejects with 400 is split in half and retried, down to single tickers (which fall back to the
        one-market endpoint)."""
        tickers = list(tickers)
        out: list[dict] = []
        for i in range(0, len(tickers), batch):
            out.extend(self._orderbook_batch(tickers[i:i + batch]))
        return out

    def _orderbook_batch(self, chunk: list[str]) -> list[dict]:
        if len(chunk) == 1:
            book = self.orderbook(chunk[0])
            return [{"ticker": chunk[0], **book}]
        try:
            body = self.get("markets/orderbooks", {"tickers": chunk})
        except requests.HTTPError as e:
            if getattr(e.response, "status_code", None) != 400:
                raise
            log.warning("orderbooks batch of %d rejected (400); splitting", len(chunk))
            mid = len(chunk) // 2
            return self._orderbook_batch(chunk[:mid]) + self._orderbook_batch(chunk[mid:])
        return body.get("orderbooks") or []


# ---- orderbook helpers ----

def book_levels(book: dict) -> dict[str, list[tuple[float, float]]]:
    """{'yes': [(price, contracts), ...], 'no': [...]} bids, best (highest) first.

    Accepts the single-market shape ({"orderbook_fp": {"yes_dollars": [[p, n], ...], ...}})
    or an already-unwrapped dict with yes_dollars / no_dollars.
    """
    inner = book.get("orderbook_fp") or book.get("orderbook") or book
    out = {}
    for side in ("yes", "no"):
        raw = inner.get(f"{side}_dollars") or []
        lv = [(to_float(p), to_float(n)) for p, n in raw]
        out[side] = sorted([x for x in lv if x[0] is not None and x[1]], key=lambda x: -x[0])
    return out


def best_asks(book: dict) -> dict:
    """Kalshi books hold bids only: a NO bid at p is a YES ask at 1 - p (and vice versa)."""
    lv = book_levels(book)
    res = {}
    for side, other in (("yes", "no"), ("no", "yes")):
        if lv[other]:
            p, n = lv[other][0]
            res[f"{side}_ask"] = round(1 - p, 4)
            res[f"{side}_ask_size"] = n
        else:
            res[f"{side}_ask"] = None
            res[f"{side}_ask_size"] = 0.0
    return res
