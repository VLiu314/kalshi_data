import pandas as pd
import pytest

from kdata import portwatch


def daily(counts, start="2026-11-01", name="Strait of Hormuz"):
    d = pd.date_range(start, periods=len(counts), freq="D")
    return pd.DataFrame({"date": d, "portid": "chokepoint6", "portname": name, "n_total": counts})


WEEK = ("If the number of transit calls through the Strait of Hormuz as reported by the IMF PortWatch is above {k} "
        "from Dec 7, 2026 to Dec 13, 2026, then the market resolves to Yes.")
PEAK = ("If the highest single-day number of transit calls through the Strait of Hormuz as reported by the IMF "
        "PortWatch is above {k} from Dec 7, 2026 to Dec 13, 2026, then the market resolves to Yes.")
MONTH = ("If the highest daily number of transit calls through the Strait of Hormuz as reported by the IMF "
         "PortWatch is at least {k} in Dec 2026, then the market resolves to Yes.")


def test_parse_rules():
    r = portwatch.parse_rules(WEEK.format(k=50))
    assert r["kind"] == "sum" and r["op"] == ">" and r["k"] == 50 and r["chokepoint"] == "Strait of Hormuz"
    assert (r["start"], r["end"]) == (pd.Timestamp("2026-12-07"), pd.Timestamp("2026-12-13"))
    r = portwatch.parse_rules(MONTH.format(k=5))
    assert r["kind"] == "max" and r["op"] == ">=" and r["end"] == pd.Timestamp("2026-12-31")
    assert portwatch.parse_rules(PEAK.format(k=9))["kind"] == "max"
    assert portwatch.parse_rules("Will it rain?") is None


def test_week_sum_partly_known():
    # Nov 1 - Dec 9: 10 a day, so Dec 7-9 are known (30) and 4 days are to come at 10/day (SD 0)
    d = daily([10] * 39)
    m = portwatch.model(d, portwatch.parse_rules(WEEK.format(k=50)))
    assert m["known"] == 30 and m["left"] == 4 and m["proj"] == 70 and m["p_yes"] == 1.0
    m = portwatch.model(d, portwatch.parse_rules(WEEK.format(k=75)))
    assert m["p_yes"] == 0.0


def test_week_sum_with_noise_and_no_data_yet():
    d = daily([8, 12] * 15)   # through Nov 30: no day of the week known yet, 7 to come at mean 10, SD ~2.03
    m = portwatch.model(d, portwatch.parse_rules(WEEK.format(k=70)))
    assert m["days_known"] == 0 and m["left"] == 7 and m["proj"] == pytest.approx(70)
    assert 0.4 < m["p_yes"] < 0.6


def test_peak_uses_known_max_and_recent_share():
    d = daily([5] * 37 + [12])   # Dec 8 had 12: already above 9
    assert portwatch.model(d, portwatch.parse_rules(PEAK.format(k=9)))["p_yes"] == 1.0
    d = daily([5] * 38)          # never above 9 in the last 28 days: YES impossible by the model
    assert portwatch.model(d, portwatch.parse_rules(PEAK.format(k=9)))["p_yes"] == 0.0
    d = daily([5] * 27 + [10])   # through Nov 28: 1 of 28 recent days above 9; 7 days to come
    p = portwatch.model(d, portwatch.parse_rules(PEAK.format(k=9)))["p_yes"]
    assert p == pytest.approx(1 - (27 / 28) ** 7)


def test_annotate_sets_model_basis_and_line():
    d = daily([10] * 39)
    mk = pd.DataFrame([{"ticker": "KXHORMUZWEEKLY-26DEC13-T50", "rules_primary": WEEK.format(k=50),
                        "fav_side": "no", "fav_ask": 0.98}])
    out = portwatch.annotate(mk, d)
    assert out.loc[0, "p_fav"] == 0.0
    assert out.loc[0, "basis"] == "30 calls in 3/7 days, proj 70 (thru Dec 9)"
    assert "model: NO wins <0.1%" in out.loc[0, "pw_line"]


def test_fetch_pages_and_parses_dates():
    pages = [{"features": [{"attributes": {"date": "2026-12-01", "portid": "c6", "portname": "Strait of Hormuz",
                                           "n_total": 7}}] * 2, "exceededTransferLimit": True},
             {"features": [{"attributes": {"date": "2026-12-02", "portid": "c6", "portname": "Strait of Hormuz",
                                           "n_total": 9}}]},
             {"features": []}]
    calls = []

    class R:
        def __init__(self, js):
            self.js = js

        def json(self):
            return self.js

    def get(url, params=None, timeout=None):
        calls.append(params["resultOffset"])
        return R(pages[len(calls) - 1])

    df = portwatch.fetch(pd.Timestamp("2026-11-01"), get=get, url="https://x/0")
    assert calls == [0, 2] and list(df["n_total"]) == [7, 9]   # duplicate day dropped; stops on a short page
