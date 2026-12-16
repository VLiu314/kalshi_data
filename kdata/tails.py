"""Backtested loss rates by strike distance: a floor under the normal model's tail.

`update.py calibrate` (kdata/calibrate.py) replays the screen's normal model on history and counts how often a
strike k SD away was actually crossed. On Dec 8 2026 the normal curve understated big moves badly. At 3 SD it gives
0.13% for a one-day move, but DOGE crossed one 0.95-1.4% of the time and WTI 0.5-0.9%. For touches it gives 0.27%,
but DOGE got touched 2.7-3.8% of the time within 7 days, and WTI fell to a strike 3 SD below 1.8% of the time within
20 trading days. The tables below are those observed one-sided rates, by direction (WTI falls further more often than
it rises): DOGE from Coinbase daily Oct 2022 - Dec 2026, WTI from EIA's daily spot (RWTC) Jan 2007 - Dec 2026,
YouTube from 132 Kalshi daily settles across 7 artists. All use a rolling 60-day vol, as the screen does.

The screen uses max(normal tail, observed tail), so the model never claims a smaller loss chance than history.
Beyond 3.5 SD it keeps the 3.5 SD rate, because there are too few samples to go further. Re-run `update.py calibrate`
and update these as data grows.
"""
from __future__ import annotations

import math

KS = [1.0, 1.5, 2.0, 2.5, 3.0, 3.5]
AS_OF = "2026-12-08"
# (underlying, "at" | "touch", "up" | "down") -> share of samples beyond k SD
PRICE = {
    ("DOGE", "at", "up"): [0.121, 0.0622, 0.0331, 0.0216, 0.0142, 0.0088],      # 1 day ahead
    ("DOGE", "at", "down"): [0.1264, 0.0575, 0.0243, 0.0149, 0.0095, 0.0041],
    ("DOGE", "touch", "up"): [0.2817, 0.1521, 0.0842, 0.055, 0.038, 0.0224],    # within 7 days
    ("DOGE", "touch", "down"): [0.3157, 0.148, 0.0842, 0.0475, 0.0272, 0.0204],
    ("WTI", "at", "up"): [0.1388, 0.0603, 0.0261, 0.0106, 0.0052, 0.0032],      # 1 trading day ahead
    ("WTI", "at", "down"): [0.1497, 0.0691, 0.0348, 0.0181, 0.0088, 0.0056],
    ("WTI", "touch", "up"): [0.246, 0.0845, 0.0274, 0.0115, 0.0063, 0.0046],    # within 20 trading days
    ("WTI", "touch", "down"): [0.2859, 0.1434, 0.0639, 0.0341, 0.0181, 0.0097],
    # crypto, Coinbase daily Oct 2022 - Dec 2026 (`update.py calibrate --coins BTC,ETH,SOL,XRP,SHIBA`)
    ("BTC", "at", "up"): [0.1237, 0.0663, 0.0379, 0.0243, 0.0128, 0.0081],
    ("BTC", "at", "down"): [0.1231, 0.0514, 0.0331, 0.0162, 0.0095, 0.0061],
    ("BTC", "touch", "up"): [0.2756, 0.1297, 0.074, 0.0468, 0.0292, 0.019],
    ("BTC", "touch", "down"): [0.2654, 0.1317, 0.074, 0.0509, 0.0346, 0.021],
    ("ETH", "at", "up"): [0.1217, 0.0622, 0.0345, 0.0196, 0.0095, 0.0068],
    ("ETH", "at", "down"): [0.1183, 0.0609, 0.0311, 0.0149, 0.0108, 0.0074],
    ("ETH", "touch", "up"): [0.2702, 0.1181, 0.0699, 0.0346, 0.019, 0.0109],
    ("ETH", "touch", "down"): [0.2933, 0.1555, 0.0862, 0.0543, 0.036, 0.0265],
    ("SOL", "at", "up"): [0.1433, 0.0703, 0.0345, 0.0176, 0.0068, 0.0061],
    ("SOL", "at", "down"): [0.1285, 0.0473, 0.025, 0.0115, 0.0061, 0.0061],
    ("SOL", "touch", "up"): [0.2946, 0.1521, 0.0801, 0.0509, 0.0353, 0.0244],
    ("SOL", "touch", "down"): [0.3001, 0.1365, 0.0706, 0.0401, 0.0265, 0.0197],
    ("XRP", "at", "up"): [0.1141, 0.0611, 0.0362, 0.0241, 0.0145, 0.0137],      # from Jan 2023
    ("XRP", "at", "down"): [0.1158, 0.045, 0.0249, 0.0185, 0.0105, 0.0048],
    ("XRP", "touch", "up"): [0.2666, 0.1502, 0.101, 0.0703, 0.0541, 0.0363],
    ("XRP", "touch", "down"): [0.3053, 0.1591, 0.0848, 0.0549, 0.0428, 0.0307],
    ("SHIB", "at", "up"): [0.1068, 0.0541, 0.0311, 0.0183, 0.0115, 0.0074],
    ("SHIB", "at", "down"): [0.119, 0.0548, 0.0257, 0.0149, 0.0101, 0.0054],
    ("SHIB", "touch", "up"): [0.241, 0.1371, 0.0815, 0.0625, 0.0475, 0.0353],
    ("SHIB", "touch", "down"): [0.3198, 0.1473, 0.0794, 0.0482, 0.0319, 0.0231],
}
# Card spend: Carbon Arc monthly YoY, each month vs the average of the 3 before it in SDs of the 12 before it,
# 588 company-months across all card prisms (`update.py calibrate --card-only`, catalog of 2026-12-15).
# "up" = month came in above the 3-month level by k SD (hurts NO / "above" bets), "down" = below.
CARD = {
    "up": [0.2075, 0.1207, 0.0663, 0.0272, 0.0187, 0.0119],
    "down": [0.2007, 0.1241, 0.0748, 0.0408, 0.0255, 0.0119],
}
VIEWS_UP = [0.265, 0.167, 0.106, 0.045, 0.038, 0.038]      # daily views above mean + k SD
VIEWS_DOWN = [0.152, 0.106, 0.038, 0.023, 0.015, 0.008]    # daily views below mean - k SD


def price_table(sym: str, mode: str, strike_above_spot: bool) -> list[float] | None:
    """Table for a price market: mode is underlying's "at" / "max" / "min"; the loss happens if the price moves
    toward the strike, so the direction is up when the strike is above spot."""
    kind = "at" if mode == "at" else "touch"
    return PRICE.get((sym, kind, "up" if strike_above_spot else "down"))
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


def floor_fav(p_fav: float | None, sd_away: float | None, table: list[float] | None) -> float | None:
    """Favorite's win chance with its loss chance floored at the observed rate for that strike distance."""
    if table is None or p_fav is None or p_fav != p_fav or p_fav < 0.5 or p_fav >= 1.0 or sd_away is None or sd_away != sd_away:
        return p_fav   # underdog, already decided (1.0), or no distance: leave as is
    return 1 - max(1 - p_fav, observed(sd_away, table))
