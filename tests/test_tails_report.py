import math

import pandas as pd
import pytest

from kdata import report, tails


AT = tails.price_table("WTI", "at", False)       # WTI falling to a strike below


def test_observed_interpolates_and_caps():
    assert tails.observed(0.5, AT) == 0
    assert tails.observed(3.0, AT) == pytest.approx(0.0088)
    assert 0.0088 > tails.observed(3.2, AT) > 0.0056
    assert tails.observed(9.0, AT) == 0.0056


def test_price_table_direction_and_kind():
    assert tails.price_table("WTI", "max", True) == tails.PRICE[("WTI", "touch", "up")]
    assert tails.price_table("DOGE", "min", False) == tails.PRICE[("DOGE", "touch", "down")]
    assert tails.price_table("XYZ", "at", True) is None


def test_floor_fav_only_raises_loss_chance():
    assert tails.floor_fav(0.9999, 3.0, AT) == pytest.approx(1 - 0.0088)
    assert tails.floor_fav(0.85, 1.0, AT) == 0.85        # normal already worse than history
    assert tails.floor_fav(1.0, 3.0, AT) == 1.0          # already decided
    assert tails.floor_fav(0.3, 3.0, AT) == 0.3          # underdog side untouched
    assert tails.floor_fav(0.99, None, AT) == 0.99
    assert tails.floor_fav(0.9999, 3.0, None) == 0.9999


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
    assert cells[2:6] == ["0.5", "", "3.0", "+2.3"]   # model, curve (none given), price, edge
    r2 = report.rows(df.assign(p_fav=None), {}, lambda x: "")[0]
    assert r2["edge"] is None and report._fmt(r2)[2] == ""
