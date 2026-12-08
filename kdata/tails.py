"""Backtested loss rates by strike distance: a floor under the normal model's tail.

`update.py calibrate` (kdata/calibrate.py) replays the screen's normal model on history. On Dec 8 2026 it found the
normal curve understates big moves badly: a strike 3 SD away was crossed ~1.2% of the time a day ahead (normal:
0.13%) and touched ~3.4% of the time within 7 days (normal: 0.27%). The tables below are those observed rates
(DOGE, Coinbase daily, Oct 2022 - Dec 2026, rolling 60-day vol; YouTube: 132 Kalshi daily settles, 7 artists).
The screen uses max(normal tail, observed tail), so the model never claims a smaller loss chance than history.

WTI has no long history yet (Kalshi keeps ~2 months), so it borrows DOGE's tables until EIA data is in; oil's
tails are probably somewhat thinner than DOGE's, so this errs on the cautious side. Beyond 3.5 SD the 3.5 SD rate
is kept (too few samples to go further). Re-run `update.py calibrate` and update these when data grows.
"""
from __future__ import annotations

import math

KS = [1.0, 1.5, 2.0, 2.5, 3.0, 3.5]
# one-sided share of samples beyond k SD (up and down pooled for prices)
PRICE_AT = [0.124, 0.060, 0.029, 0.018, 0.012, 0.0065]     # price on a date, 1 day ahead
PRICE_TOUCH = [0.299, 0.150, 0.084, 0.051, 0.033, 0.021]   # ever above / below within 7 days
VIEWS_UP = [0.265, 0.167, 0.106, 0.045, 0.038, 0.038]      # daily views above mean + k SD
VIEWS_DOWN = [0.152, 0.106, 0.038, 0.023, 0.015, 0.008]    # daily views below mean - k SD
AS_OF = "2026-12-08"


def observed(k: float, table: list[float]) -> float:
    """Observed tail at k SD, log-linear between grid points; 0 below 1 SD (the normal curve is fine there)."""
    if k is None or k != k or k < KS[0]:
        return 0.0
    if k >= KS[-1]:
        return table[-1]
    for (k0, p0), (k1, p1) in zip(zip(KS, table), zip(KS[1:], table[1:])):
        if k0 <= k <= k1:
            w = (k - k0) / (k1 - k0)
            return math.exp((1 - w) * math.log(p0) + w * math.log(p1))
    return 0.0


def floor_fav(p_fav: float | None, sd_away: float | None, table: list[float]) -> float | None:
    """Favorite's win chance with its loss chance floored at the observed rate for that strike distance."""
    if p_fav is None or p_fav != p_fav or p_fav < 0.5 or p_fav >= 1.0 or sd_away is None or sd_away != sd_away:
        return p_fav   # underdog, already decided (1.0), or no distance: leave as is
    return 1 - max(1 - p_fav, observed(sd_away, table))
