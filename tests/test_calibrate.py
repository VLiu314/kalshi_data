import math

import numpy as np
import pandas as pd

from kdata import calibrate as cal


def walk(n, rng, scale=0.02, df=None):
    r = rng.standard_t(df, n) * math.sqrt((df - 2) / df) * scale if df else rng.normal(0, scale, n)
    return 100 * np.exp(np.concatenate([[0], np.cumsum(r)]))


def test_normal_walk_is_calibrated():
    rng = np.random.default_rng(0)
    c = walk(20000, rng)
    z = cal.at_z(c, 1)
    rows = {r["k"]: r for r in cal.tail_rows(z, -z, "at")}
    assert abs(rows[2.0]["up"] / rows[2.0]["model"] - 1) < 0.2
    assert abs(rows[2.0]["down"] / rows[2.0]["model"] - 1) < 0.2


def test_vol_uses_only_past_returns():
    c = np.array([100.0] * 30 + [200.0])       # a jump on the last bar must not show in the vol before it
    v = cal._vols(c, 60)
    assert v[29] == 0 and np.isnan(v[0])
    assert len(cal.at_z(c, 1)) == 0              # zero vol everywhere before the jump: no samples


def test_fat_tails_show_up_in_ratio_and_t_fit():
    rng = np.random.default_rng(1)
    c = walk(20000, rng, df=3)
    z = cal.at_z(c, 1)
    rows = {r["k"]: r for r in cal.tail_rows(z, -z, "at")}
    assert rows[3.0]["up"] / rows[3.0]["model"] > 1.5
    assert cal.fit_t(z) <= 4
    assert cal.fit_t(cal.at_z(walk(20000, np.random.default_rng(2)), 1)) >= 15


def test_touch_matches_reflection_roughly_for_a_fine_path():
    rng = np.random.default_rng(3)
    c = walk(30000, rng, scale=0.01)
    up, dn = cal.touch_z(c, c, c, 20)
    rows = {r["k"]: r for r in cal.tail_rows(up, dn, "touch")}
    # discrete daily monitoring touches less often than the continuous reflection formula says
    assert 0.5 < rows[1.5]["up"] / rows[1.5]["model"] < 1.05


def test_t_tail_matches_normal_and_known_value():
    assert abs(cal.t_tail(2.0, math.inf) - (1 - cal._phi(2.0))) < 1e-12
    # unit-variance t(4) at 3 SD: P(T4 > 3*sqrt(2)) = 0.00662
    assert abs(cal.t_tail(3.0, 4) - 0.00662) < 2e-4


def test_views_z_scores_against_earlier_values_only():
    h = pd.DataFrame({"code": "TAY", "kind": "day", "date": pd.date_range("2026-11-01", periods=7),
                      "views": [10, 12, 11, 9, 10, 30, 10.0]})
    z = cal.views_z(h)
    assert len(z) == 2 and z[0] > 10           # the spike is far above the first five days
    assert z[1] < 1


def test_tail_table_renders():
    lines = cal.table("x", cal.tail_rows(np.array([0.0, 3.2]), np.array([0.0, 0.0])))
    assert any("| 3 |" in l for l in lines)


def test_ewma_vol_reacts_faster_than_rolling():
    rng = np.random.default_rng(4)
    r = np.concatenate([rng.normal(0, 0.01, 200), rng.normal(0, 0.05, 10)])
    c = 100 * np.exp(np.concatenate([[0], np.cumsum(r)]))
    assert cal._vols(c, 60, "ewma")[-1] > cal._vols(c, 60)[-1]
