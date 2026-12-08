import math

import pandas as pd
import pytest

from kdata import report, tails


def test_observed_interpolates_and_caps():
    assert tails.observed(0.5, tails.PRICE_AT) == 0
    assert tails.observed(3.0, tails.PRICE_AT) == pytest.approx(0.012)
    assert 0.012 > tails.observed(3.2, tails.PRICE_AT) > 0.0065
    assert tails.observed(9.0, tails.PRICE_AT) == 0.0065


def test_floor_fav_only_raises_loss_chance():
    assert tails.floor_fav(0.9999, 3.0, tails.PRICE_AT) == pytest.approx(0.988)
    assert tails.floor_fav(0.85, 1.0, tails.PRICE_AT) == 0.85        # normal already worse than history
    assert tails.floor_fav(1.0, 3.0, tails.PRICE_TOUCH) == 1.0       # already decided
    assert tails.floor_fav(0.3, 3.0, tails.PRICE_AT) == 0.3          # underdog side untouched
    assert tails.floor_fav(0.99, None, tails.PRICE_AT) == 0.99


def test_fee_per_contract_rounds_per_order():
    assert report.fee_per_contract(0.97, 1) == pytest.approx(0.01)
    assert report.fee_per_contract(0.97, 100) == pytest.approx(0.0021)


def test_rows_edge_is_net_of_fee_and_lose_column():
    df = pd.DataFrame([{"ticker": "KXWTI-26DEC08-T85.99", "series_ticker": "KXWTI", "event_ticker": "KXWTI-26DEC08",
                        "title": "WTI", "yes_sub_title": "$85.99 or above", "fav_side": "no", "fav_ask": 0.97,
                        "p_fav": 0.995, "depth_contracts": 100.0, "depth_profit": 2.79, "hours_to_close": 8.0}])
    r = report.rows(df, {}, lambda x: "")[0]
    assert r["edge"] == pytest.approx(100 * (0.995 - 0.97 - 0.0021))
    cells = report._fmt(r)
    assert cells[2] == "0.5 vs 3.0" and cells[3] == "+2.3"
    r2 = report.rows(df.assign(p_fav=None), {}, lambda x: "")[0]
    assert r2["edge"] is None and report._fmt(r2)[2] == ""
