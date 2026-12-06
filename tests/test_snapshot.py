from datetime import datetime, timezone

import pandas as pd
import pytest

from kdata import markets, snapshot, store, watchlist
from kdata.client import Client

NOW = datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc)

SERIES = [
    {"ticker": "KXDOGEMINMON", "title": "Doge min monthly", "category": "Crypto"},
    {"ticker": "KXBBYCC", "title": "Best Buy Credit Card Spend", "category": "Financials"},
    {"ticker": "KXNFLX", "title": "NFL thing", "category": "Sports"},
    {"ticker": "KXRAIN", "title": "Rain in NYC", "category": "Climate"},
]


def mkt(ticker, yes_ask, yes_ask_size, yes_bid, yes_bid_size, close="2026-12-07T05:00:00Z"):
    return {"ticker": ticker, "event_ticker": ticker.rsplit("-", 1)[0], "yes_ask_dollars": f"{yes_ask:.4f}",
            "yes_ask_size_fp": f"{yes_ask_size:.2f}", "yes_bid_dollars": f"{yes_bid:.4f}",
            "yes_bid_size_fp": f"{yes_bid_size:.2f}", "no_ask_dollars": f"{1 - yes_bid:.4f}",
            "no_bid_dollars": f"{1 - yes_ask:.4f}", "close_time": close}


MARKETS = {
    "KXDOGEMINMON": [mkt("KXDOGEMINMON-26DEC31-T0.04", 0.03, 10, 0.02, 500),    # NO ask 0.98, size 500
                     mkt("KXDOGEMINMON-26DEC31-T0.10", 0.60, 10, 0.55, 10)],
    "KXBBYCC": [mkt("KXBBYCC-26DEC-T97", 0.97, 25, 0.95, 5, close="2026-12-31T15:00:00Z")],
}
ALL_OPEN = [mkt("KXRAIN-26DEC07-T1", 0.98, 40, 0.96, 3), mkt("KXNFLX-26DEC07-A", 0.99, 9, 0.9, 1),
            mkt("KXRAIN-26DEC07-T2", 0.50, 40, 0.45, 3), MARKETS["KXBBYCC"][0]]


class Resp:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


def fake_get(url, params=None):
    params = params or {}
    if url.endswith("/series"):
        return Resp({"series": SERIES, "cursor": ""})
    if url.endswith("/events"):
        return Resp({"events": [{"event_ticker": params["series_ticker"] + "-E", "title": "an event"}], "cursor": ""})
    if url.endswith("/markets"):
        rows = MARKETS.get(params["series_ticker"], []) if "series_ticker" in params else ALL_OPEN
        return Resp({"markets": rows, "cursor": ""})
    if url.endswith("markets/orderbooks"):
        return Resp({"orderbooks": [{"ticker": t, "orderbook_fp": {"yes_dollars": [["0.0200", "500.00"]],
                                                                   "no_dollars": [["0.0100", "7.00"]]}}
                                    for t in params["tickers"].split(",")]})
    raise AssertionError(url)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    wl = tmp_path / "wl.toml"
    wl.write_text('[[group]]\nname = "DOGE"\nseries = ["KXDOGEMINMON", "KXGONE"]\n\n'
                  '[[group]]\nname = "Card spend"\ntitle_contains = ["credit card spend"]\n')
    monkeypatch.setattr(watchlist, "PATH", wl)
    return tmp_path


def client():
    return Client(base_url="https://x/v2", rps=1000, get=fake_get, sleep=lambda s: None)


def test_favorite_picks_tradable_side():
    assert markets.favorite({"yes_ask_dollars": 0.97, "yes_ask_size_fp": 40}) == ("yes", 0.97, 40.0)
    assert markets.favorite({"yes_ask_dollars": 0.97, "yes_ask_size_fp": 0}) == (None, None, 0.0)
    assert markets.favorite({"no_ask_dollars": 1.0, "yes_bid_size_fp": 5}) == (None, None, 0.0)
    assert markets.favorite({"yes_ask_dollars": 0.5, "yes_ask_size_fp": 9, "no_ask_dollars": 0.98,
                             "yes_bid_size_fp": 5}) == ("no", 0.98, 5.0)


def test_watchlist_resolves_tickers_and_title_patterns():
    wl = watchlist.resolve([{"name": "A", "series": ["X"]}, {"name": "B", "title_contains": ["card spend"]}], SERIES)
    assert wl == {"X": "A", "KXBBYCC": "B"}


def test_snapshot_writes_partitions_and_summary(env):
    written, lines = snapshot.snapshot(client(), "2026-12-06", NOW)
    assert "snapshots/markets/dt=2026-12-06/part.parquet" in written
    m = pd.read_parquet(env / "snapshots/markets/dt=2026-12-06/part.parquet")
    assert set(m["ticker"]) == {"KXDOGEMINMON-26DEC31-T0.04", "KXDOGEMINMON-26DEC31-T0.10", "KXBBYCC-26DEC-T97"}
    doge = m.set_index("ticker").loc["KXDOGEMINMON-26DEC31-T0.04"]
    assert (doge["fav_side"], doge["fav_ask"], doge["fav_ask_size"], doge["group"]) == ("no", 0.98, 500.0, "DOGE")
    books = pd.read_parquet(env / "snapshots/orderbooks/dt=2026-12-06/part.parquet")
    assert set(books["ticker"]) == {"KXDOGEMINMON-26DEC31-T0.04", "KXBBYCC-26DEC-T97"}  # only 95c+
    assert (env / "ref/series.parquet").exists() and (env / "ref/events/dt=2026-12-06/part.parquet").exists()
    text = "\n".join(lines)
    assert "Not found on Kalshi (check the ticker): KXGONE" in text
    assert "| KXDOGEMINMON-26DEC31-T0.04 | no | 0.98 | 500 | 18.0 |" in text


def test_discover_skips_watchlist_sports_and_low_asks(env):
    written, lines = snapshot.discover(client(), "2026-12-06", NOW)
    d = pd.read_parquet(env / "discovery/dt=2026-12-06/part.parquet")
    assert d["ticker"].tolist() == ["KXRAIN-26DEC07-T1"]
    assert d["category"].tolist() == ["Climate"]
    assert "| KXRAIN | Rain in NYC | Climate | 1 | 40 |" in "\n".join(lines)


def test_today_ny_uses_new_york_date():
    assert snapshot.today_ny(datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc)) == "2026-12-06"


def test_main_push_uploads_then_skips_same_day(env, monkeypatch, capsys):
    moto = pytest.importorskip("moto")
    for k, v in {"R2_ACCESS_KEY_ID": "k", "R2_SECRET_ACCESS_KEY": "s",
                 "R2_ENDPOINT": "https://s3.us-east-1.amazonaws.com", "R2_BUCKET": "kalshi-data"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("R2_PREFIX", raising=False)
    monkeypatch.setattr(snapshot, "Client", client)
    from kdata import remote
    with moto.mock_aws():
        cfg = remote.config()
        remote.client(cfg).create_bucket(Bucket="kalshi-data")
        assert snapshot.main(["--push"]) == 0
        keys = remote.list_objects(remote.client(cfg), cfg)
        dt = snapshot.today_ny()
        assert f"snapshots/markets/dt={dt}/part.parquet" in keys and f"state/runs/snapshot-{dt}.json" in keys
        capsys.readouterr()
        assert snapshot.main(["--push"]) == 0
        assert "already in R2" in capsys.readouterr().out
