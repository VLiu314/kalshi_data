from datetime import datetime, timezone

import pandas as pd
import pytest

from kdata import carbonarc as ca, cardpaper as cp, screen
from tests.test_carbonarc import CATALOG, RULES_BBY, first_print_rows

NOW = datetime(2026, 12, 21, 11, 0, tzinfo=timezone.utc)


def mk(ticker, k, yes_ask, no_ask, fav_side, fav_ask):
    return {"ticker": ticker, "series_ticker": "KXBBYCC", "event_ticker": ticker.rsplit("-", 1)[0],
            "rules_primary": RULES_BBY.format(k=k), "strike_type": "greater", "floor_strike": k,
            "yes_ask_dollars": yes_ask, "no_ask_dollars": no_ask, "yes_ask_size_fp": 500.0, "yes_bid_size_fp": 400.0,
            "fav_side": fav_side, "fav_ask": fav_ask, "fav_ask_size": 500.0, "close_time": "2027-01-05T04:59:00Z"}


def test_build_prices_every_strike_and_picks_edges():
    p, a = ca.prism_rows(CATALOG), ca.array_rows(CATALOG)
    m = pd.DataFrame([mk("KXBBYCC-05JAN27-T100", 100, 0.80, 0.22, "yes", 0.80),   # model ~98.8%: YES edge
                      mk("KXBBYCC-05JAN27-T103", 103, 0.50, 0.52, "yes", 0.50),   # near the projection: no edge
                      mk("KXBBYCC-05JAN27-T107", 107, 0.40, 0.62, "no", 0.62)])   # model says NO: NO edge
    df = cp.build(m, p, a, first_print_rows(), "2026-12-21", NOW, screen.DEFAULT_RULES)
    assert list(df["ticker"]) == list(m["ticker"]) and df["eligible"].all() and (df["days_known"] == 20).all()
    x = df.set_index("ticker")
    assert x.loc["KXBBYCC-05JAN27-T100", "side"] == "yes" and x.loc["KXBBYCC-05JAN27-T100", "price"] == 0.80
    assert x.loc["KXBBYCC-05JAN27-T100", "edge"] == pytest.approx(x.loc["KXBBYCC-05JAN27-T100", "p_yes"] - 0.80
                                                                  - 0.07 * 0.8 * 0.2)
    assert pd.isna(x.loc["KXBBYCC-05JAN27-T103", "side"])
    assert x.loc["KXBBYCC-05JAN27-T107", "side"] == "no" and x.loc["KXBBYCC-05JAN27-T107", "price"] == 0.62
    assert x.loc["KXBBYCC-05JAN27-T100", "email_pick"] and not x.loc["KXBBYCC-05JAN27-T103", "email_pick"]


def test_no_bets_before_min_days():
    p, a = ca.prism_rows(CATALOG), ca.array_rows(CATALOG)
    df = cp.build(pd.DataFrame([mk("KXBBYCC-05JAN27-T100", 100, 0.80, 0.22, "yes", 0.80)]), p, a, None,
                  "2026-12-21", NOW, {**screen.DEFAULT_RULES})
    assert df["eligible"].all()
    old = cp.MIN_DAYS
    try:
        cp.MIN_DAYS = 21
        df = cp.build(pd.DataFrame([mk("KXBBYCC-05JAN27-T100", 100, 0.80, 0.22, "yes", 0.80)]), p, a, None,
                      "2026-12-21", NOW, {**screen.DEFAULT_RULES})
    finally:
        cp.MIN_DAYS = old
    assert not df["eligible"].any() and df["side"].isna().all()


def test_score_first_bet_per_market_and_names_weighted():
    rows = []
    for d, edge in (("2026-12-20", 0.10), ("2026-12-21", 0.12)):
        rows.append({"date": d, "ticker": "A-1", "series_ticker": "A", "eligible": True, "side": "yes", "price": 0.8,
                     "edge": edge, "p_yes": 0.95, "yes_bid": 0.78, "yes_ask": 0.80, "email_pick": True})
    for t in ("B-1", "B-2", "B-3"):
        rows.append({"date": "2026-12-20", "ticker": t, "series_ticker": "B", "eligible": True, "side": "no",
                     "price": 0.7, "edge": 0.1, "p_yes": 0.1, "yes_bid": 0.3, "yes_ask": 0.32, "email_pick": False})
    df = pd.DataFrame(rows)
    res = {"A-1": "yes", "B-1": "yes", "B-2": "yes", "B-3": "yes"}   # A wins, the B ladder all loses together
    r = cp.score(df, res)
    assert r["bets"] == 4 and r["won"] == 1 and r["names"] == 2
    win_a = 100 * (1 - 0.8 - cp.fee(0.8))
    lose_b = 100 * (0 - 0.7 - cp.fee(0.7))
    assert r["cents"] == pytest.approx((win_a + 3 * lose_b) / 4)
    assert r["cents_by_name"] == pytest.approx((win_a + lose_b) / 2)
    assert not r["passed"]


def test_next_month():
    assert cp.next_month("2026-12") == "2027-01" and cp.next_month("2027-01") == "2027-02"
