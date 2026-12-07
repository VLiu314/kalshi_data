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
    subject, body, n = screen.screen(DT, NOW, use_r2=False)
    assert n == 2 and subject == "Kalshi screen 2026-12-31: 2 watchlist market(s) at 0.97+ with liquidity"
    assert body.index("KXDOGEMAXMON-26DEC31-1") < body.index("KXWTIMAX-26DEC31-T70")   # soonest close first
    assert "T60" not in body and "T50" not in body and "27JAN31" not in body
    # 25 @ 0.97 + 100 @ 0.98 = 122.25, fees 0.02 + 0.07 -> cost 122.34, pays 125 - 122.34
    assert "buy YES at 0.97: 25 contracts at that ask, 125 up to 0.99 (cost $122, pays $3 after fees if right)" in body
    assert "closes Thu 18:47 ET, in 13.0 h" in body
    assert "closes in 90 min" in body.replace("Thu 07:17 ET, ", "")


def test_screen_includes_discovery_and_handles_nothing(env):
    store.write_parquet(pd.DataFrame([row("KXOTHER-26DEC31-A", "yes", 0.98, 40, 20, group=None)]),
                        store.DATA / store.partition("discovery", DT))
    subject, body, n = screen.screen(DT, NOW, use_r2=False)
    assert n == 2 and subject.endswith("(+1 outside)") and "OUTSIDE THE WATCHLIST" in body and "KXOTHER-26DEC31-A" in body
    subject, body, n = screen.screen(DT, NOW + timedelta(days=5), use_r2=False)
    assert n == 0 and subject == "Kalshi screen 2026-12-31: nothing on the watchlist today" and "nothing meets the rules" in body


def test_main_sends_email_and_ntfy(env, monkeypatch):
    sent, pushed = [], []
    monkeypatch.setattr(alert, "send", lambda msg: sent.append(msg["Subject"]) or True)
    monkeypatch.setattr(screen, "push_ntfy", lambda t, b: pushed.append(t) or True)
    monkeypatch.setattr(screen, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: NOW)}))
    assert screen.main([]) == 0
    assert sent == pushed == ["Kalshi screen 2026-12-31: 2 watchlist market(s) at 0.97+ with liquidity"]


def test_ntfy_push(monkeypatch):
    calls = []
    monkeypatch.setenv("NTFY_TOPIC", "my-topic")
    assert screen.push_ntfy("t", "b", post=lambda url, **k: calls.append((url, k["headers"]["Title"]))) is True
    assert calls == [("https://ntfy.sh/my-topic", "t")]
    monkeypatch.setenv("NTFY_TOPIC", "")
    assert screen.push_ntfy("t", "b", post=lambda *a, **k: None) is False
