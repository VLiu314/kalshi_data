import json
from pathlib import Path

import pytest
import requests

from kdata import http
from kdata.client import Client, best_asks, book_levels, parse_record

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text())


class FakeResp:
    def __init__(self, body, status=200, headers=None):
        self._body, self.status_code, self.headers = body, status, headers or {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


class Recorder:
    """Stands in for http.get: returns queued bodies and records each call."""

    def __init__(self, *bodies):
        self.bodies = list(bodies)
        self.calls = []

    def __call__(self, url, params=None):
        self.calls.append((url, dict(params or {})))
        return FakeResp(self.bodies.pop(0))


def make_client(*bodies):
    rec = Recorder(*bodies)
    return Client(base_url="https://example.test/v2", rps=1000, get=rec, sleep=lambda s: None), rec


def test_parse_record_converts_dollars_and_fp_and_flattens_nested():
    m = parse_record(load("markets_page1.json")["markets"][0])
    assert m["yes_ask_dollars"] == pytest.approx(0.97)
    assert m["yes_ask_size_fp"] == pytest.approx(40.0)
    assert m["floor_strike"] == 70
    assert json.loads(m["price_ranges"])[0]["step"] == "0.0100"
    assert parse_record({"last_price_dollars": ""})["last_price_dollars"] is None


def test_paginate_follows_cursor_until_empty():
    c, rec = make_client(load("markets_page1.json"), load("markets_page2.json"))
    tickers = [m["ticker"] for m in c.markets(status="open", series_ticker=None)]
    assert tickers == ["KXWTIMAX-26DEC31-T70", "KXDOGEMAX-26DEC31-T0.50"]
    assert rec.calls[0] == ("https://example.test/v2/markets", {"status": "open", "limit": 1000})
    assert rec.calls[1][1]["cursor"] == "abc123"
    assert c.calls == 2


def test_paginate_max_pages_stops_early():
    c, rec = make_client(load("markets_page1.json"), load("markets_page2.json"))
    assert len(list(c.paginate("markets", "markets", max_pages=1))) == 1
    assert len(rec.calls) == 1


def test_orderbooks_batches_100_tickers_per_call():
    c, rec = make_client({"orderbooks": [{}] * 100}, {"orderbooks": [{}] * 100}, {"orderbooks": [{}] * 50})
    books = c.orderbooks(f"T{i}" for i in range(250))
    assert len(books) == 250
    assert [len(p["tickers"]) for _, p in rec.calls] == [100, 100, 50]


def test_throttle_spaces_requests():
    now = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    c = Client(base_url="https://x/v2", rps=5, get=Recorder({}, {}, {}), clock=lambda: now[0], sleep=sleep)
    c.get("a"), c.get("b"), c.get("c")
    assert slept == [pytest.approx(0.2), pytest.approx(0.2)]


def test_book_levels_and_best_asks_from_bids_only():
    book = load("orderbook.json")
    lv = book_levels(book)
    assert lv["yes"][0] == (0.96, 250.0)  # best bid first
    a = best_asks(book)
    assert a["yes_ask"] == pytest.approx(0.97)  # 1 - best NO bid (0.03)
    assert a["yes_ask_size"] == 40.0
    assert a["no_ask"] == pytest.approx(0.04)   # 1 - best YES bid (0.96)
    assert best_asks({"orderbook_fp": {"yes_dollars": [], "no_dollars": None}})["yes_ask"] is None


def test_http_get_retries_429_then_succeeds(monkeypatch):
    seq = [FakeResp({}, 429, {"Retry-After": "2"}), FakeResp({"ok": True})]

    class S:
        def get(self, url, params=None, timeout=None):
            return seq.pop(0)

    monkeypatch.setattr(http, "session", lambda: S())
    waits = []
    r = http.get("https://x", sleep=waits.append)
    assert r.json() == {"ok": True}
    assert waits == [2.0]


def test_http_get_raises_rate_limited_after_tries(monkeypatch):
    class S:
        def get(self, url, params=None, timeout=None):
            return FakeResp({}, 429)

    monkeypatch.setattr(http, "session", lambda: S())
    with pytest.raises(http.RateLimited):
        http.get("https://x", tries=3, sleep=lambda s: None)


def test_http_get_does_not_retry_4xx(monkeypatch):
    calls = []

    class S:
        def get(self, url, params=None, timeout=None):
            calls.append(url)
            return FakeResp({}, 404)

    monkeypatch.setattr(http, "session", lambda: S())
    with pytest.raises(requests.HTTPError):
        http.get("https://x", sleep=lambda s: None)
    assert len(calls) == 1


def test_caller_limit_and_max_pages_are_not_sent_as_wrong_params():
    c, rec = make_client(load("markets_page1.json"))
    list(c.markets(status="open", limit=5, max_pages=1))
    assert rec.calls == [("https://example.test/v2/markets", {"status": "open", "limit": 5})]


def test_orderbooks_splits_rejected_batch():
    class R400:
        status_code = 400

    calls = []

    def get(url, params=None):
        calls.append((url, params))
        if url.endswith("markets/orderbooks") and len(params["tickers"]) > 2:
            raise requests.HTTPError("400", response=R400())
        if url.endswith("markets/orderbooks"):
            return FakeResp({"orderbooks": [{"ticker": t} for t in params["tickers"]]})
        return FakeResp({"orderbook_fp": {"yes_dollars": [], "no_dollars": []}})

    c = Client(base_url="https://x/v2", rps=1000, get=get, sleep=lambda s: None)
    books = c.orderbooks(["A", "B", "C", "D", "E"])
    assert [b["ticker"] for b in books] == ["A", "B", "C", "D", "E"]
    assert calls[0][1]["tickers"] == ["A", "B", "C", "D", "E"]
