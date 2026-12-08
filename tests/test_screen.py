from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from kdata import alert, screen, store, watchlist

NOW = datetime(2026, 12, 31, 10, 47, tzinfo=timezone.utc)   # 5:47 am ET
DT = "2026-12-31"


def row(ticker, side, ask, size, hours, group="WTI"):
    return {"ticker": ticker, "group": group, "series_ticker": ticker.split("-")[0], "title": "WTI high",
            "yes_sub_title": "Above $70", "fav_side": side, "fav_ask": ask, "fav_ask_size": size,
            "close_time": (NOW + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    wl = tmp_path / "wl.toml"
    wl.write_text('[[group]]\nname = "WTI"\nseries = ["KXWTIMAX"]\n[rules]\nmin_contracts = 20\nmin_profit = 0\n')
    monkeypatch.setattr(watchlist, "PATH", wl)
    markets = pd.DataFrame([
        row("KXWTIMAX-26DEC31-T70", "yes", 0.97, 25, 13),     # hit
        row("KXWTIMAX-26DEC31-T60", "no", 0.98, 5, 13),       # too few contracts
        row("KXWTIMAX-26DEC31-T50", "yes", 0.95, 500, 13),    # ask too low
        row("KXWTIMAX-27JAN31-T70", "yes", 0.99, 500, 24 * 30),  # closes too late
        {**row("KXDOGEMAXMON-26DEC31-1", "no", 0.99, 100, 1.5, group="DOGE"), "title": None},  # hit, soonest
    ])
    store.write_parquet(markets, store.DATA / store.partition("snapshots/markets", DT))
    # YES asks on T70 come from NO bids: 0.03 -> 0.97 (25), 0.02 -> 0.98 (100), 0.05 -> 0.95 (ignored, below ask_min)
    books = pd.DataFrame({"ticker": ["KXWTIMAX-26DEC31-T70"] * 4, "side": ["no", "no", "no", "yes"],
                          "price": [0.05, 0.03, 0.02, 0.96], "contracts": [999, 25, 100, 7], "rank": [0, 1, 2, 0]})
    store.write_parquet(books, store.DATA / store.partition("snapshots/orderbooks", DT))
    return tmp_path


def test_rules_merge_defaults(env):
    r = screen.rules()
    assert r["min_contracts"] == 20 and r["ask_min"] == 0.97 and r["max_hours_to_close"] == 48


def test_screen_flags_liquid_markets_with_depth(env):
    store.write_parquet(pd.DataFrame([{"ticker": "KXWTIMAX", "title": "WTI oil high"}]),
                        store.DATA / "ref/series.parquet")
    subject, body, page, n = screen.screen(DT, NOW, use_r2=False)
    assert n == 2 and subject == "Kalshi screen 2026-12-31: 2 watchlist market(s) at 0.97+ with liquidity"
    assert "T60" not in body and "T50" not in body and "27JAN31" not in body
    # one table per group; WTI row: 25 @ 0.97 + 100 @ 0.98 -> 125 contracts, cost 122.34, pays $3
    assert body.index("DOGE") < body.index("WTI\n")
    # short name from the series title + Kalshi's yes_sub_title
    line = next(ln for ln in body.splitlines() if ln.startswith("WTI oil high > $70"))
    assert line.split()[5:] == ["YES", "0.97", "3.0", "125", "$3", "13.0", "h"]   # no model: only the price lose %
    assert "Prices as of Thu Dec 31, 5:47 AM ET" in body   # no snapshot_ts in the fixture: falls back to now
    assert "https://kalshi.com/markets/kxwtimax/wti-oil-high/kxwtimax-26dec31" in body
    assert "90 min" in body
    assert "HOW TO READ THIS" in body and "Edge:" in body
    # HTML: linked label, table header, notes
    assert '<a href="https://kalshi.com/markets/kxwtimax/wti-oil-high/kxwtimax-26dec31"' in page
    assert ">WTI oil high &gt; $70</a>" in page and "<th" in page and "How to read this" in page


def test_screen_includes_discovery_and_handles_nothing(env):
    store.write_parquet(pd.DataFrame([row("KXOTHER-26DEC31-A", "yes", 0.98, 40, 20, group=None)]),
                        store.DATA / store.partition("discovery", DT))
    subject, body, page, n = screen.screen(DT, NOW, use_r2=False)
    assert n == 2 and subject.endswith("(+1 outside)") and "Outside the watchlist" in body
    assert "kalshi.com/markets/kxother/kxother/kxother-26dec31" in body
    subject, body, page, n = screen.screen(DT, NOW + timedelta(days=5), use_r2=False)
    assert n == 0 and subject == "Kalshi screen 2026-12-31: nothing on the watchlist today"
    assert "Watchlist\n\n  (none)" in body and "None today." in page


def test_main_sends_email_and_ntfy(env, monkeypatch):
    sent, pushed = [], []
    monkeypatch.setattr(alert, "send", lambda msg: sent.append(msg) or True)
    monkeypatch.setattr(screen, "push_ntfy", lambda t, b: pushed.append(t) or True)
    monkeypatch.setattr(screen, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: NOW)}))
    assert screen.main([]) == 0
    assert [m["Subject"] for m in sent] == pushed == ["Kalshi screen 2026-12-31: 2 watchlist market(s) at 0.97+ with liquidity"]
    assert sent[0].is_multipart() and [p.get_content_type() for p in sent[0].iter_parts()] == ["text/plain", "text/html"]


def test_ntfy_push(monkeypatch):
    calls = []
    monkeypatch.setenv("NTFY_TOPIC", "my-topic")
    assert screen.push_ntfy("t", "b", post=lambda url, **k: calls.append((url, k["headers"]["Title"]))) is True
    assert calls == [("https://ntfy.sh/my-topic", "t")]
    monkeypatch.setenv("NTFY_TOPIC", "")
    assert screen.push_ntfy("t", "b", post=lambda *a, **k: None) is False


def test_labels_override_and_event_period(env):
    wl = watchlist.PATH
    wl.write_text(wl.read_text() + '[labels]\nKXWTIMAX = "WTI high"\n')
    store.write_parquet(pd.DataFrame([{"event_ticker": "KXWTIMAX-26DEC31", "sub_title": "In 2026"}]),
                        store.DATA / store.partition("ref/events", DT))
    _, body, page, _ = screen.screen(DT, NOW, use_r2=False)
    assert ">WTI high &gt; $70, 2026</a>" in page


@pytest.mark.parametrize("args,want", [
    (("Will the WTI crude oil settlement price be above 89.99 USD/Bbl on Dec 8, 2026?", "Above $89.99", "",
      "WTI", "Dec 8, 2026"), "WTI > $89.99, Dec 8"),
    (("Will the The Wendy's Company credit card spend index for the United States be above 94.5 for December "
      "2026?", "Above 94.5", "", "", "December 2026"), "Wendy's card spend > 94.5, Dec"),
    (("Will Taylor Swift have above 13M daily views at any point during November 30, 2026 - December 6, 2026?",
      "Above 13M", "", "", "Taylor Swift: November 30, 2026 - December 6, 2026"), "Taylor Swift top day > 13M, Nov 30 - Dec 6"),
    (("Will the maximum WTI front month settle price reach $115.01 by Dec 31, 2026?", "$115.01 or above", "",
      "WTI high", "In 2026"), "WTI high ≥ $115.01, 2026"),
    # discovery markets have no event row: the period comes from the title
    (("Will there be more than 280 transit calls through the Suez Canal from Nov 30, 2026 to Dec 6, 2026?",
      "Above 280", "Traffic through the Suez Canal", "", ""), "Suez Canal traffic > 280, Nov 30 - Dec 6"),
    (("Will the Federal Reserve Hike rates by 0bps at their December 2026 meeting?", "Fed maintains rate",
      "Fed meeting", "", ""), "Fed meeting: Fed maintains rate, Dec"),
])
def test_report_label(args, want):
    from kdata import report
    assert report.label(*args, year="2026") == want
