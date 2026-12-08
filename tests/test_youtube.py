from datetime import datetime, timezone

import pandas as pd
import pytest

from kdata import store, watchlist, youtube as yt

NOW = datetime(2026, 12, 7, 10, 47, tzinfo=timezone.utc)   # Mon 5:47 am ET


def test_parse_event_and_title():
    assert yt.parse_event("KXYTVIEWSD-TAY26DEC01") == ("KXYTVIEWSD", "TAY", pd.Timestamp("2026-12-01"))
    assert yt.parse_event("KXYTVIEWSW-YE26DEC06") == ("KXYTVIEWSW", "YE", pd.Timestamp("2026-12-06"))
    assert yt.parse_event("KXYTVIEWSHIGH-ARI27JAN") == ("KXYTVIEWSHIGH", "ARI", None)
    assert yt.parse_event("KXWTI-26DEC0714") is None
    assert yt.artist_name("Will NBA YoungBoy have above 9M daily views at any point during December 2026?") == "NBA YoungBoy"
    assert yt.views_value("14,224,601") == 14224601 and yt.views_value("Yes") is None


class FakeClient:
    def historical_markets(self, series_ticker=None, **k):
        if series_ticker == "KXYTVIEWSD":
            return [{"event_ticker": "KXYTVIEWSD-TAY26SEP01", "expiration_value": "10,000,000",
                     "title": "Will Taylor Swift have above 9M daily views on Sep 1, 2026?"}]
        return []

    def markets(self, series_ticker=None, status=None, **k):
        assert status == "settled"
        if series_ticker == "KXYTVIEWSD":
            return [{"event_ticker": "KXYTVIEWSD-TAY26DEC01", "expiration_value": "14,224,601",
                     "title": "Will Taylor Swift have above 13.5M daily views on Dec 1, 2026?"}] * 3
        if series_ticker == "KXYTVIEWSW":
            return [{"event_ticker": "KXYTVIEWSW-TAY26NOV29", "expiration_value": "14,362,470",
                     "title": "Will Taylor Swift have above 15.2M daily views at any point during ..."}]
        raise AssertionError(series_ticker)


def test_kalshi_history_dedupes_and_skips_monthly():
    h = yt.kalshi_history(FakeClient())
    assert list(h["kind"]) == ["day", "day", "week"]
    assert list(h["views"]) == [10_000_000, 14_224_601, 14_362_470]
    assert set(h["artist"]) == {"Taylor Swift"}


def history():
    days = pd.date_range("2026-10-01", "2026-12-05", freq="D")
    rows = [{"code": "TAY", "artist": "Taylor Swift", "kind": "day", "date": d,
             "views": 14e6 + (1e6 if i % 2 else -1e6)} for i, d in enumerate(days)]
    rows += [{"code": "TAY", "artist": "Taylor Swift", "kind": "week", "date": pd.Timestamp("2026-11-29"),
              "views": 15.1e6}]
    return pd.DataFrame(rows)


def mk(et, title, k, side="no"):
    return {"ticker": f"{et}-{k}", "event_ticker": et, "title": title, "floor_strike": k, "fav_side": side,
            "fav_ask": 0.97, "close_time": "2026-12-08T15:00:00Z"}


def test_annotate_daily_and_period_markets():
    cv = pd.DataFrame({"code": ["TAY"] * 3, "view_count": [1e9, 1.003e9, 1.0055e9],
                       "ts": ["2026-12-05", "2026-12-06", "2026-12-07"]})
    m = pd.DataFrame([
        mk("KXYTVIEWSD-TAY26DEC07", "Will Taylor Swift have above 20M daily views on Dec 7, 2026?", 20e6),
        mk("KXYTVIEWSW-TAY26DEC13", "Will Taylor Swift have above 20M daily views at any point during ...", 20e6),
        mk("KXYTVIEWSW-TAY26DEC06", "Will Taylor Swift have above 14.5M daily views at any point during ...",
           14.5e6, side="yes"),
        mk("KXWTI-26DEC0714", "WTI", 80),
    ])
    a = yt.annotate(m, history(), cv, NOW)
    day, week, done, other = a.iloc[0], a.iloc[1], a.iloc[2], a.iloc[3]
    assert day["yt_line"].startswith("Taylor Swift: avg 14.0M daily views (SD 1.0M, 60 days of Kalshi settles); "
                                     "strike 20.0M is 5.9 SD above")
    assert "recent weekly highs 15.1M" in day["yt_line"]
    assert "official channel ~2.5M/day lately (7d avg 2.8M; YouTube API proxy" in day["yt_line"]
    # 5.9 SD under a normal curve, but past settles went 3.5+ SD above the mean 3.8% of the time (kdata/tails.py)
    assert day["p_fav"] == pytest.approx(1 - 0.038) and day["yt_line"].endswith("model: NO wins 96.2%")
    assert week["p_fav"] < day["p_fav"]          # 8 days left to beat it instead of 1
    assert done["p_fav"] == 1.0                    # a day in the week already beat 14.5M
    assert other["yt_line"] is None


def test_weekly_highs_model_when_no_daily_settles():
    wk = pd.DataFrame([{"code": "OLI", "artist": "Olivia Rodrigo", "kind": "week",
                        "date": pd.Timestamp("2026-11-01") + pd.Timedelta(weeks=i), "views": v}
                       for i, v in enumerate([7.9e6, 8.7e6, 9.3e6, 9.1e6])])
    m = pd.DataFrame([mk("KXYTVIEWSW-OLI26DEC13", "Will Olivia Rodrigo have above 10.5M daily views at any point during x",
                         10.5e6)])
    a = yt.annotate(m, wk, None, NOW).iloc[0]
    assert a["yt_line"].startswith("Olivia Rodrigo: weekly highs avg 8.8M (SD 0.6M, 4 weeks of Kalshi settles); "
                                   "strike 10.5M is 2.8 SD above")
    assert 0.95 < a["p_fav"] < 0.97     # floored at the observed tail for 2.8 SD


def test_update_channels_searches_once_and_honors_overrides(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    wl = tmp_path / "wl.toml"
    wl.write_text('[youtube.channels]\n"Drake" = "UCdrake"\n')
    monkeypatch.setattr(watchlist, "PATH", wl)
    store.write_json({"TAY": {"artist": "Taylor Swift", "channel_id": "UCtay"},
                      "BAD": {"artist": "Bad Bunny", "channel_id": "UCtopic", "channel_title": "Bad Bunny - Topic",
                              "source": "search"}}, tmp_path / yt.CHANNELS_STATE)
    calls = []

    class R:
        def __init__(self, b):
            self.b = b

        def json(self):
            return self.b

    def get(url, params=None, headers=None, **k):
        calls.append((url, params, headers))
        return R({"items": [{"id": {"channelId": "UCtopic"}, "snippet": {"channelId": "UCtopic", "title": "Bad Bunny - Topic"}},
                            {"id": {"channelId": "UCbad"}, "snippet": {"channelId": "UCbad", "title": "Bad Bunny"}}]})

    ch, notes = yt.update_channels({"TAY": "Taylor Swift", "DRA": "Drake", "BAD": "Bad Bunny"}, "k", False, get)
    assert len(calls) == 1 and calls[0][1]["q"] == "Bad Bunny" and calls[0][2] == {"X-Goog-Api-Key": "k"}
    assert "k" not in str(calls[0][1].values())
    assert ch["DRA"]["channel_id"] == "UCdrake" and ch["TAY"]["channel_id"] == "UCtay"
    assert ch["BAD"]["channel_id"] == "UCbad" and "matched channel 'Bad Bunny'" in notes[0]


def test_channel_views_batches_50():
    seen = []

    class R:
        def __init__(self, ids):
            self.ids = ids

        def json(self):
            return {"items": [{"id": i, "statistics": {"viewCount": "123"}} for i in self.ids]}

    def get(url, params=None, headers=None, **k):
        ids = params["id"].split(",")
        seen.append(len(ids))
        return R(ids)

    out = yt.channel_views([f"UC{i}" for i in range(120)], "k", get)
    assert seen == [50, 50, 20] and out["UC7"] == 123.0
