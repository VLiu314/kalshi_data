import math
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from kdata import underlying as u

NOW = datetime(2026, 12, 30, 10, 47, tzinfo=timezone.utc)


class Resp:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


def test_coinbase_chunks_requests_by_300_candles():
    calls = []

    def get(url, params=None, **k):
        calls.append(params)
        t0 = int(datetime.fromisoformat(params["start"]).timestamp())
        return Resp([[t0, 0.09, 0.11, 0.1, 0.1, 5]])

    df = u.coinbase("DOGE-USD", 3600, NOW - timedelta(days=35), NOW, get=get)
    assert len(calls) == 3 and list(df.columns[:5]) == ["ts", "low", "high", "open", "close"]
    assert df["ts"].is_monotonic_increasing


def test_yahoo_parses_chart():
    body = {"chart": {"result": [{"timestamp": [1764900000, 1764986400],
                                  "indicators": {"quote": [{"open": [70, 71], "high": [72, 73], "low": [69, 70],
                                                            "close": [71.5, None]}]}}]}}
    seen = {}
    df = u.yahoo("CL=F", get=lambda url, **k: seen.update(k) or Resp(body))
    assert len(df) == 1 and df["close"].iloc[0] == 71.5 and "Mozilla" in seen["headers"]["User-Agent"]


class FakeClient:
    def __init__(self, fail=False):
        self.fail = fail

    def markets(self, series_ticker=None, status=None, **k):
        if self.fail:
            raise RuntimeError("kalshi down")
        if status == "settled":
            return [{"event_ticker": f"KXWTI-26DEC0{d}14", "close_time": f"2026-12-0{d}T19:30:00Z",
                     "expiration_value": str(80 + d)} for d in (1, 2, 3) for _ in range(3)]
        # Dec 7 event: YES mid 0.9 at 80, 0.7 at 82, 0.3 at 84 -> crosses 0.5 at 83
        return [{"event_ticker": "KXWTI-26DEC0714", "close_time": "2026-12-07T19:30:00Z", "strike_type": "greater",
                 "floor_strike": k, "yes_bid_dollars": p - 0.01, "yes_ask_dollars": p + 0.01}
                for k, p in ((84, 0.3), (80, 0.9), (82, 0.7))] + [
                {"event_ticker": "KXWTI-26DEC0814", "close_time": "2026-12-08T19:30:00Z", "strike_type": "greater",
                 "floor_strike": 50, "yes_bid_dollars": 0.98, "yes_ask_dollars": 0.99}]


def doge_get(url, params=None, **k):
    if "yahoo" in url:
        raise RuntimeError("429")
    return Resp([[int(datetime.fromisoformat(params["start"]).timestamp()), 0.09, 0.11, 0.1, 0.1, 5]])


def test_wti_settles_from_kalshi_with_implied_spot():
    bars, errors = u.fetch(NOW, get=doge_get, client=FakeClient())
    w = bars[bars["symbol"] == "WTI"].sort_values("ts")
    assert not errors
    assert list(w["close"]) == [81, 82, 83, pytest.approx(83.0)]
    assert list(w["interval"]) == ["1d", "1d", "1d", "implied"]
    assert u.spot(bars, "WTI") == pytest.approx(83.0)


def test_fetch_survives_failing_sources():
    bars, errors = u.fetch(NOW, get=doge_get, client=FakeClient(fail=True))
    assert set(bars["symbol"]) == {"BTC", "ETH", "SOL", "XRP", "DOGE", "SHIB"}
    assert len(errors) == 2 and all("WTI" in e for e in errors)


def test_series_info_and_price_format():
    assert u.series_info("KXBTCD") == ("BTC", "at") and u.series_info("KXETH") == ("ETH", "at")
    assert u.series_info("KXETHMAXY") == ("ETH", "max") and u.series_info("KXXRPMINMON") == ("XRP", "min")
    assert u.series_info("KXSHIBAD") == ("SHIB", "at") and u.series_info("KXBTCEVENT") == ("BTC", "at")
    assert u.series_info("KXWTI") == ("WTI", "at") and u.series_info("KXHYPE") is None
    assert u.series_info("KXBTCPRICE") is None
    assert [u.fmt_price(v) for v in (90123.456, 81.21, 1.13991, 0.101234, 0.0000049)] == \
        ["90,123.46", "81.21", "1.140", "0.1012", "0.000004900"]


def test_p_yes_formulas():
    s, sig_t = 100.0, 0.1
    # value on a date: P(X > 100) = 0.5; between symmetric band
    assert u.p_yes("at", "greater", 100, None, s, None, sig_t) == pytest.approx(0.5)
    assert u.p_yes("at", "less", None, 100, s, None, sig_t) == pytest.approx(0.5)
    band = u.p_yes("at", "between", 90, 110, s, None, sig_t)
    assert 0.6 < band < 0.75
    # ever above: reflection = 2 x the terminal probability; already touched -> 1
    k = 100 * math.exp(0.2)   # 2 SD away
    assert u.p_yes("max", "greater", k, None, s, 105, sig_t) == pytest.approx(2 * (1 - u._phi(2)))
    assert u.p_yes("max", "greater", k, None, s, 130, sig_t) == 1.0
    assert u.p_yes("min", "less", None, 100 * math.exp(-0.2), s, 95, sig_t) == pytest.approx(2 * u._phi(-2))
    assert u.p_yes("max", "between", 1, 2, s, None, sig_t) is None


def bars_frame():
    days = pd.date_range(end=pd.Timestamp(NOW).normalize(), periods=90, freq="D", tz="UTC")
    rows = [{"symbol": "DOGE", "interval": "1d", "ts": t, "open": 0.1, "high": 0.105, "low": 0.095,
             "close": 0.1 * (1.03 if i % 2 else 1.0), "source": "x"} for i, t in enumerate(days)]
    hours = pd.date_range(end=pd.Timestamp(NOW).floor("h"), periods=35 * 24, freq="h", tz="UTC")
    rows += [{"symbol": "DOGE", "interval": "1h", "ts": t, "open": 0.1, "high": 0.118 if i == 500 else 0.104,
              "low": 0.096, "close": 0.1, "source": "x"} for i, t in enumerate(hours)]
    rows += [{"symbol": "WTI", "interval": "1d", "ts": t, "open": 80, "high": 81, "low": 79,
              "close": 80 * (1.01 if i % 2 else 1.0), "source": "y"} for i, t in enumerate(days)]
    return pd.DataFrame(rows)


def test_annotate_and_describe():
    mk = pd.DataFrame([
        {"ticker": "KXDOGEMAXMON-DOGE-26DEC31-013", "series_ticker": "KXDOGEMAXMON", "strike_type": "greater",
         "floor_strike": 0.13, "cap_strike": None, "fav_side": "no", "fav_ask": 0.97,
         "open_time": "2026-12-01T05:00:00Z", "close_time": "2026-12-31T04:59:00Z", "custom_strike": None},
        {"ticker": "KXWTI-26DEC31-T70", "series_ticker": "KXWTI", "strike_type": "greater", "floor_strike": 70.0,
         "cap_strike": None, "fav_side": "yes", "fav_ask": 0.98, "open_time": "2026-12-28T05:00:00Z",
         "close_time": "2026-12-31T19:30:00Z",
         "custom_strike": '{"strike_date": "2026-12-31T14:30:00-05:00"}'},
        {"ticker": "KXOTHER-1", "series_ticker": "KXOTHER", "fav_side": "yes", "fav_ask": 0.98},
    ])
    a = u.annotate(mk, bars_frame(), NOW)
    doge, wti, other = a.iloc[0], a.iloc[1], a.iloc[2]
    assert doge["underlying"] == "DOGE" and doge["extreme"] == pytest.approx(0.118)
    assert 0 < doge["days_left"] < 1 and doge["p_fav"] > 0.99
    assert wti["days_left"] == 2 and wti["p_fav"] > 0.99 and wti["extreme"] is None
    assert other["underlying"] is None
    line = u.describe(next(a.itertuples()))
    assert line.startswith("DOGE 0.1000 now, high since open 0.1180; strike 0.1300 is ") and line.endswith("model: NO wins >99.9%")
    assert u.describe(list(a.itertuples())[2]) == ""


def test_annotate_without_bars_adds_empty_columns():
    a = u.annotate(pd.DataFrame([{"ticker": "X"}]), None, NOW)
    assert a["p_fav"].isna().all()
