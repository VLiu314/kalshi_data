from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from kdata import rain

NOW = datetime(2027, 1, 15, 11, tzinfo=timezone.utc)
RULES = "If the total precipitation at CLISEA in Seattle in Jan 2027 is strictly greater than {k} inches, then Yes."


def market(k, city="SEA"):
    return {"ticker": f"KXRAIN{city}M-27JAN-{k}", "event_ticker": f"KXRAIN{city}M-27JAN", "floor_strike": k,
            "strike_type": "greater", "rules_primary": RULES.format(k=k).replace("SEA", city)}


def book(bid, ask, n=100.0):
    return {"orderbook_fp": {"yes_dollars": [[str(bid), str(n)]], "no_dollars": [[str(round(1 - ask, 2)), str(n)]]}}


def test_series_and_station_matching():
    assert rain.SERIES_RE.match("KXRAINSEAM") and not rain.SERIES_RE.match("KXRAIN")
    assert not rain.SERIES_RE.match("KXRAINWKND")
    assert rain.station_of(RULES) == "SEA" and rain.station_of("rain at Central Park, New York") == "NYC"
    assert rain.station_of("rain at KAPC in Napa") is None


def test_dry_forecast_leaves_the_month_near_where_it_is():
    # 14 of 17 days left are forecast bone dry, so most of the chance of 3 more inches comes from history's 10%
    dry = rain.total_draws("PHX", date(2027, 1, 15), 1.0, np.zeros(51))
    wet = rain.total_draws("PHX", date(2027, 1, 15), 1.0, np.full(51, 4.0))
    assert rain.chance_above(dry, 4.0) < 0.05 < 0.6 < rain.chance_above(wet, 4.0)
    assert dry.min() >= 1.0
    assert (dry == rain.total_draws("PHX", date(2027, 1, 15), 1.0, np.zeros(51))).all()   # repeatable


def test_decide_buys_only_past_the_edge_after_fees():
    # YES at 0.50 costs 1.75c in fees: 0.56 is a 4.25c edge (no), 0.58 is 6.25c (yes)
    assert rain.decide(0.56, 0.48, 0.50) is None
    side, price, edge = rain.decide(0.58, 0.48, 0.50)
    assert (side, price) == ("yes", 0.50) and edge == pytest.approx(0.0625)
    side, price, edge = rain.decide(0.30, 0.48, 0.50)
    assert (side, price) == ("no", 0.52) and edge == pytest.approx(0.48 - 0.30 - 0.07 * 0.48 * 0.52)
    assert rain.decide(0.9, 0.1, 0.7) is None       # spread too wide
    assert rain.decide(0.9, None, 0.5) is None      # one-sided book


def test_size_counts_only_levels_that_keep_the_edge():
    b = {"orderbook_fp": {"yes_dollars": [], "no_dollars": [["0.50", "100"], ["0.45", "40"], ["0.30", "999"]]}}
    assert rain.size_with_edge(b, "yes", 0.63) == 140       # asks 0.50 and 0.55 qualify, 0.70 doesn't


def test_parse_cli_skips_preliminary_and_missing():
    f = lambda st, prod, v: {"properties": {"station": st, "product": prod, "precip_month": v}}
    body = {"features": [f("KSEA", "202701150830-KSEW-CDUS46-CLISEA", 3.21), f("KNYC", "202701142130-KOKX-X-Y", 1.0),
                         f("KPHX", "202701150830-KPSR-X-Y", 0.0001), f("KLAX", "202701150830-KLOX-X-Y", None)]}
    assert rain.parse_cli(body, date(2027, 1, 14)) == {"SEA": 3.21, "PHX": 0.0}


def test_build_logs_prices_and_says_what_it_skipped():
    ms = [market(1), market(5), market(8), market(5, "ZZZ"), market(5, "NYC")]
    books = {ms[1]["ticker"]: book(0.40, 0.44), ms[2]["ticker"]: book(0.05, 0.09)}
    fc = {s: np.full(51, 6.0) for s in rain.params()["stations"]}
    df, skipped = rain.build(date(2027, 1, 15), ms, books, {"SEA": 2.0}, fc, NOW)
    assert list(df["strike"]) == [5, 8]
    assert skipped == {"already above the strike": 1, "city not in the model": 1, "no climate report yet": 1}
    assert df["p_yes"].iloc[0] > 0.8 and df["side"].iloc[0] == "yes" and df["size_with_edge"].iloc[0] == 100
    assert "KXRAINSEAM-27JAN-5" in "\n".join(rain.summary(date(2027, 1, 15), df, skipped, set()))


def test_forecast_subtracts_the_first_six_hours_and_matches_members(monkeypatch):
    n = len(rain.params()["stations"])
    monkeypatch.setattr(rain, "_tp_messages", lambda run, step, get: {str(i): (step, i) for i in range(51)})
    monkeypatch.setattr(rain, "_at_stations", lambda m, pts: np.full(n, m[0] / 100 + m[1]))
    out = rain.forecast(date(2027, 1, 15), 14)
    assert len(out["SEA"]) == 51 and np.allclose(out["SEA"], 14 * 24 / 100)


def test_score_counts_each_market_once_and_applies_both_rules():
    r = lambda d, t, p, bid, ask, side, price: dict(date=d, ticker=t, station=t[0], p_yes=p, yes_bid=bid, yes_ask=ask,
                                                    side=side, price=price, size_with_edge=10.0)
    df = pd.DataFrame([r("2027-01-14", "A", 0.8, 0.48, 0.50, "yes", 0.50), r("2027-01-15", "A", 0.9, 0.58, 0.60, "yes", 0.60),
                       r("2027-01-14", "B", 0.1, 0.48, 0.50, "no", 0.52), r("2027-01-14", "C", 0.5, 0.48, 0.50, None, None)])
    s = rain.score(df, {"A": "yes", "B": "no", "C": "no"})
    assert s["bets"] == 2 and s["won"] == 2 and s["passed"]
    assert s["cents"] == pytest.approx(100 * ((1 - .50 - .0175) + (1 - .52 - .07 * .52 * .48)) / 2)
    s = rain.score(df, {"A": "no", "B": "yes", "C": "no"})
    assert s["won"] == 0 and not s["passed"]


def test_outside_the_window_does_nothing(monkeypatch, capsys):
    monkeypatch.setattr(rain, "today_ny", lambda now=None: "2027-01-25")
    monkeypatch.setattr(rain, "forecast", lambda *a: pytest.fail("should not run"))
    assert rain.main([]) == 0 and "nothing to do on day 25" in capsys.readouterr().out


def archive(hours, members=45, rate=1 / 3600):
    """A fake dynamical.org store: every member rains `rate` mm/s times (member index + 1) everywhere."""
    import xarray as xr
    v = np.broadcast_to(rate * (np.arange(members) + 1.0)[None, None, :, None, None], (1, len(hours), members, 3, 4))
    return xr.Dataset({"precipitation_surface": (("init_time", "lead_time", "ensemble_member", "latitude", "longitude"),
                                                 v.copy())},
                      coords={"init_time": [np.datetime64("2027-01-15", "ns")],
                              "lead_time": np.array(hours, "timedelta64[h]").astype("timedelta64[ns]"),
                              "latitude": [50.0, 40.0, 30.0], "longitude": [-120.0, -100.0, -90.0, -75.0]})


def test_archive_rain_adds_up_rates_between_two_lead_times():
    ds = archive([0, 3, 6, 12, 18, 24, 30])
    got = rain.archive_rain(ds, date(2027, 1, 15), 6, 30)["SEA"]
    assert np.allclose(got, 24 * np.arange(1, 46) / 25.4)          # 1 mm an hour for 24 hours, by member
    with pytest.raises(ValueError, match="no 2027-01-16 run"):
        rain.archive_rain(ds, date(2027, 1, 16), 6, 30)
    with pytest.raises(ValueError, match="not available"):
        rain.archive_rain(ds, date(2027, 1, 15), 6, 48)
    ds["precipitation_surface"][0, 3] = np.nan
    with pytest.raises(ValueError, match="incomplete"):
        rain.archive_rain(ds, date(2027, 1, 15), 6, 30)


def test_extra_forecasts_never_stop_the_original(monkeypatch):
    def boom(name):
        raise OSError("bucket is down")
    monkeypatch.setattr(rain, "_open_archive", boom)
    tail, ai, problems = rain.extra_forecasts(date(2027, 1, 5), 27)
    assert tail is None and ai is None and len(problems) == 2
    ms = [market(5)]
    fc = {s: np.full(51, 6.0) for s in rain.params()["stations"]}
    df, _ = rain.build(date(2027, 1, 5), ms, {ms[0]["ticker"]: book(0.40, 0.44)}, {"SEA": 2.0}, fc, NOW, tail, ai)
    assert df["p_yes"].notna().all() and df["p_yes_long"].isna().all() and df["p_yes_ai"].isna().all()


def test_tail_moves_only_the_new_versions():
    ms, wet = [market(6)], {s: np.full(101, 9.0) for s in rain.params()["stations"]}
    dry = {s: np.zeros(101) for s in wet}
    fc = {s: np.full(51, 1.0) for s in wet}
    a, b = (rain.build(date(2027, 1, 5), ms, {}, {"SEA": 1.0}, fc, NOW, t, fc)[0].iloc[0] for t in (wet, dry))
    assert a["p_yes"] == b["p_yes"] and a["p_yes_long"] > b["p_yes_long"] + 0.3 and a["p_yes_ai"] > b["p_yes_ai"] + 0.3


def test_as_version_picks_days_and_reworks_the_bet():
    r = dict(ticker="A", station="A", p_yes=0.5, p_yes_long=0.8, p_yes_ai=np.nan, yes_bid=0.48, yes_ask=0.50, side=None,
             price=None, edge=None, size_with_edge=0.0)
    df = pd.DataFrame([r | {"date": "2027-01-05"}, r | {"date": "2027-01-15"}])
    late = rain.as_version(df, "p_yes_long", rain.LATE)
    assert list(late["date"]) == ["2027-01-15"] and late["side"].iloc[0] == "yes" and late["price"].iloc[0] == 0.5
    assert rain.score(late, {"A": "yes"})["bets"] == 1
    assert rain.score(rain.as_version(df, "p_yes", rain.LATE), {"A": "yes"})["bets"] == 0
    assert rain.as_version(df, "p_yes_ai", rain.LATE).empty
