"""Backtest of the screen's models: does a strike the model calls k SD away get crossed as often as the model says?

    python update.py calibrate [--days 1500] [--out calibration.md]

The screen's Model % (kdata/underlying.py, kdata/youtube.py) assumes moves are normal (lognormal for prices) with
the SD of the last 60 values. A favorite at 97-99c lives on the 1-3% loss tail, so what matters is whether
"k SD away" really loses as rarely as the normal curve says. This replays the same recipe over history:

    at     price on a date (KXWTI, KXWTIW): z = ln(P[t+h] / P[t]) / (vol_t * sqrt(h))
    touch  ever above/below during the period (KXDOGEMAX/MIN, KXWTIMAX/MIN): the highest high (lowest low) over
           the next h bars, scaled the same way; the model's chance is 2 x the one-sided normal tail
    views  YouTube daily views: z = (views_t - mean) / SD of the up to 60 earlier settled values

vol_t uses only data before t (no look-ahead). Each price section is repeated with an EWMA vol for comparison. For each k it prints how often z went past k (upper and lower
tail) next to what the model assumed, and a ratio (2.0x = the model understates that loss chance by half).
It also fits a Student-t (unit variance) to the one-day moves: the degrees of freedom say how fat the tails are
(normal = infinity; 3-5 = fat).

Data, all free: DOGE daily candles from Coinbase (~4 years); WTI from Yahoo CL=F (10 years) when it answers,
else EIA's daily WTI spot (needs EIA_API_KEY, free at eia.gov/opendata), else Kalshi's own KXWTI settles
(~2 months, too short to say much); YouTube from Kalshi's settled view-count markets. Windows overlap for
h > 1, so neighbouring samples are not independent: read small counts as rough.
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from . import http, underlying, youtube
from .client import Client

log = logging.getLogger("calibrate")

WINDOW = underlying.VOL_DAYS        # same look-back as the screen
MIN_WINDOW = 20                     # the screen's minimum too
KS = [1.0, 1.5, 2.0, 2.5, 3.0, 3.5]
T_DFS = [2.5, 3, 3.5, 4, 5, 6, 8, 10, 15, 30, 100]
EIA = "https://api.eia.gov/v2/petroleum/pri/spt/data/"


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


# ---- standardized moves ----

EWMA_LAMBDA = 0.94                  # RiskMetrics daily decay: recent days count more


def _vols(close: np.ndarray, window: int = WINDOW, method: str = "rolling") -> np.ndarray:
    """vol[t] from the daily log returns that end at or before t, NaN while fewer than MIN_WINDOW.
    rolling: SD of the last `window` (what the screen uses). ewma: exponentially weighted, lambda 0.94."""
    r = pd.Series(np.diff(np.log(close)))
    if method == "ewma":
        s = np.sqrt((r * r).ewm(alpha=1 - EWMA_LAMBDA, adjust=True, min_periods=MIN_WINDOW).mean()).to_numpy()
    else:
        s = r.rolling(window, min_periods=MIN_WINDOW).std().to_numpy()
    return np.concatenate([[np.nan], s])        # vol[t] uses returns up to bar t


def at_z(close, horizon: int, window: int = WINDOW, method: str = "rolling") -> np.ndarray:
    """ln(P[t+h]/P[t]) / (vol_t sqrt(h)) for every t with a vol and a bar h ahead."""
    c = np.asarray(close, dtype=float)
    v = _vols(c, window, method)
    out = []
    for t in range(len(c) - horizon):
        if np.isnan(v[t]) or v[t] <= 0:
            continue
        out.append(math.log(c[t + horizon] / c[t]) / (v[t] * math.sqrt(horizon)))
    return np.array(out)


def touch_z(close, high, low, horizon: int, window: int = WINDOW,
            method: str = "rolling") -> tuple[np.ndarray, np.ndarray]:
    """(up, down): highest high and lowest low over bars t+1..t+h, as log distance from close[t] in vol_t sqrt(h).
    down is reported as a positive number (how far below)."""
    c, hi, lo = (np.asarray(x, dtype=float) for x in (close, high, low))
    v = _vols(c, window, method)
    up, dn = [], []
    for t in range(len(c) - horizon):
        if np.isnan(v[t]) or v[t] <= 0:
            continue
        s = v[t] * math.sqrt(horizon)
        up.append(math.log(hi[t + 1:t + horizon + 1].max() / c[t]) / s)
        dn.append(-math.log(lo[t + 1:t + horizon + 1].min() / c[t]) / s)
    return np.array(up), np.array(dn)


def views_z(history: pd.DataFrame, window: int = youtube.HISTORY_DAYS, min_n: int = 5) -> np.ndarray:
    """For each artist's daily settle, (value - mean) / SD of the earlier ones (at most `window`, at least min_n)."""
    out = []
    d = history[history["kind"] == "day"].sort_values("date")
    for _, g in d.groupby("code"):
        v = g["views"].astype(float).to_numpy()
        for i in range(min_n, len(v)):
            prior = v[max(0, i - window):i]
            sd = prior.std(ddof=1)
            if sd > 0:
                out.append((v[i] - prior.mean()) / sd)
    return np.array(out)


def card_z(prisms: pd.DataFrame, recent: int = 3, window: int = 12, min_n: int = 6) -> np.ndarray:
    """Card spend: each company's full month scored as the screen scores the rest of a month, before any days
    are in: (value - mean of the previous `recent` months) / SD of the previous `window` (at least min_n)."""
    from . import carbonarc
    card = prisms[carbonarc._is_card(prisms) & (prisms["series"] == "hist_yoy")]
    out = []
    for _, g in card.groupby(["prism_id", "entity_name"]):
        h = g.drop_duplicates("period", keep="last").sort_values("period")
        h = h[h["period"] < str(g["data_through"].max())[:7]]   # complete months only
        v = h["value"].astype(float).to_numpy()
        for i in range(min_n, len(v)):
            prior = v[max(0, i - window):i]
            sd = prior.std(ddof=1)
            if sd > 0:
                out.append((v[i] - prior[-recent:].mean()) / sd)
    return np.array(out)


# ---- tables ----

def tail_rows(up: np.ndarray, down: np.ndarray, model: str = "at", ks=KS) -> list[dict]:
    """Observed share of samples beyond k on each side vs the model's chance (one-sided normal, or 2x for touch)."""
    rows = []
    for k in ks:
        p = 1 - _phi(k)
        p = min(1.0, 2 * p) if model == "touch" else p
        o_up, o_dn = float((up > k).mean()) if len(up) else float("nan"), \
            float((down > k).mean()) if len(down) else float("nan")
        rows.append({"k": k, "n": int(len(up)), "model": p, "up": o_up, "down": o_dn,
                     "n_up": int((up > k).sum()), "n_down": int((down > k).sum())})
    return rows


def _pct(x: float) -> str:
    if x != x:
        return "-"
    return f"{100 * x:.2f}%" if x >= 0.001 or x == 0 else f"{100 * x:.3f}%"


def _ratio(o: float, m: float) -> str:
    if o != o or m <= 0:
        return "-"
    return f"{o / m:.1f}x"


def table(title: str, rows: list[dict], up_label="above", down_label="below") -> list[str]:
    if not rows or rows[0]["n"] == 0:
        return [f"### {title}", "", "no data", ""]
    out = [f"### {title}", "", f"{rows[0]['n']:,} samples", "",
           f"| strike k SD away | model says | went {up_label} | ratio | went {down_label} | ratio |",
           "|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        out.append(f"| {r['k']:g} | {_pct(r['model'])} | {_pct(r['up'])} ({r['n_up']}) | {_ratio(r['up'], r['model'])} "
                   f"| {_pct(r['down'])} ({r['n_down']}) | {_ratio(r['down'], r['model'])} |")
    return out + [""]


# ---- Student-t fit ----

def _t_logpdf_unit(z: np.ndarray, df: float) -> np.ndarray:
    """log density of a Student-t rescaled to variance 1."""
    s = math.sqrt(df / (df - 2))
    x = z * s
    c = math.lgamma((df + 1) / 2) - math.lgamma(df / 2) - 0.5 * math.log(df * math.pi)
    return c - (df + 1) / 2 * np.log1p(x * x / df) + math.log(s)


def fit_t(z: np.ndarray, dfs=T_DFS) -> float | None:
    """Degrees of freedom (from a grid) that maximise the likelihood of z under a unit-variance t."""
    z = z[np.isfinite(z)]
    if len(z) < 30:
        return None
    ll = {df: float(_t_logpdf_unit(z, df).sum()) for df in dfs}
    ll["normal"] = float((-0.5 * z * z - 0.5 * math.log(2 * math.pi)).sum())
    best = max(ll, key=ll.get)
    return math.inf if best == "normal" else float(best)


def t_tail(k: float, df: float) -> float:
    """P(Z > k) for a unit-variance t, by numeric integration (no scipy)."""
    if math.isinf(df):
        return 1 - _phi(k)
    xs = np.linspace(k, k + 60, 60001)
    f = np.exp(_t_logpdf_unit(xs, df))
    return float(np.sum((f[1:] + f[:-1]) / 2 * np.diff(xs)))


# ---- data ----

def doge_daily(now: datetime, days: int, get=http.get) -> pd.DataFrame:
    return underlying.coinbase("DOGE-USD", 86400, now - timedelta(days=days), now, get)


def eia_wti(key: str, get=http.get) -> pd.DataFrame:
    params = {"api_key": key, "frequency": "daily", "data[0]": "value", "facets[series][]": "RWTC",
              "sort[0][column]": "period", "sort[0][direction]": "desc", "length": 5000}
    rows = get(EIA, params=params).json()["response"]["data"]
    df = pd.DataFrame(rows)
    df = pd.DataFrame({"ts": pd.to_datetime(df["period"], utc=True), "close": pd.to_numeric(df["value"], errors="coerce")})
    df = df[df["close"] > 0].sort_values("ts").reset_index(drop=True)
    df["high"] = df["low"] = df["close"]
    return df


def wti_daily(now: datetime, get=http.get, client=None) -> tuple[pd.DataFrame | None, str]:
    """Longest WTI daily history we can get. WTI touch markets settle on daily settles, so high = low = close."""
    errors: list[str] = []
    sources = [("Yahoo CL=F 10y", lambda: underlying.yahoo("CL=F", "10y", get))]
    key = (os.environ.get("EIA_API_KEY") or "").strip()
    if key:
        sources.append(("EIA WTI spot (RWTC)", lambda: eia_wti(key, get)))
    sources.append(("Kalshi KXWTI settles",
                    lambda: underlying.kalshi_wti(client or Client(), now).query("interval == '1d'")))
    df, name = underlying.first_ok(sources, errors, "WTI")
    if df is not None:
        df = df[df["close"] > 0].sort_values("ts").reset_index(drop=True)
        df["high"] = df["low"] = df["close"]
    return df, name or "none"


# ---- report ----

def section_prices(name: str, src: str, df: pd.DataFrame, at_h: list[int], touch_h: list[int],
                   unit: str) -> tuple[list[str], dict]:
    lines = [f"## {name}", "", f"Source: {src}, {len(df):,} daily bars "
             f"({df['ts'].min():%Y-%m-%d} to {df['ts'].max():%Y-%m-%d}). Vol = SD of the last {WINDOW} daily moves.", ""]
    c, hi, lo = df["close"].to_numpy(), df["high"].to_numpy(), df["low"].to_numpy()
    z1 = at_z(c, 1)
    df_t = fit_t(z1)
    summary = {"t_df": df_t, "n1": len(z1)}
    for h in at_h:
        z = at_z(c, h)
        lines += table(f"Price {h} {unit}{'s' if h > 1 else ''} ahead (KXWTI-style 'above/below on a date')",
                       tail_rows(z, -z, "at"))
    for h in touch_h:
        up, dn = touch_z(c, hi, lo, h)
        lines += table(f"Ever above / below within {h} {unit}s (monthly high/low style)", tail_rows(up, dn, "touch"),
                       "up to", "down to")
    # same tests with an EWMA vol, to see how much of the gap is vol that reacts too slowly
    ze = at_z(c, 1, method="ewma")
    lines += table(f"Same, 1 {unit} ahead, with EWMA vol (lambda {EWMA_LAMBDA})", tail_rows(ze, -ze, "at"))
    if touch_h:
        h = touch_h[min(1, len(touch_h) - 1)]
        up, dn = touch_z(c, hi, lo, h, method="ewma")
        lines += table(f"Same, ever above / below within {h} {unit}s, with EWMA vol", tail_rows(up, dn, "touch"),
                       "up to", "down to")
    if df_t is not None:
        lines += [f"Student-t fit to one-day moves: **{'normal' if math.isinf(df_t) else f'{df_t:g} degrees of freedom'}**. "
                  "One-sided loss chance by strike distance:", "",
                  "| k SD | normal | fitted t |", "|---:|---:|---:|"]
        for k in (2.0, 2.5, 3.0, 3.5):
            lines.append(f"| {k:g} | {_pct(1 - _phi(k))} | {_pct(t_tail(k, df_t))} |")
        lines.append("")
    return lines, summary


class _Skip(Exception):
    pass


def report(now: datetime, days: int, get=http.get, client=None, coins: list[str] | None = None,
           coins_only: bool = False, card: pd.DataFrame | None = None, card_only: bool = False) -> str:
    lines = [f"# Model calibration, {now:%Y-%m-%d}", "",
             "How often a strike k SD away was actually crossed, vs the model's normal-curve chance. "
             "Ratio above 1 = the model understates the chance of losing.", ""]
    try:
        if card_only:
            raise _Skip
        d = doge_daily(now, days, get)
        lines += section_prices("DOGE", "Coinbase DOGE-USD daily candles", d, [1, 3, 7], [1, 7, 30], "day")[0]
    except _Skip:
        pass
    except Exception as e:      # one source failing must not sink the rest
        log.warning("DOGE failed: %s", e)
        lines += ["## DOGE", "", f"failed: {e}", ""]
    if card_only and card is not None:
        lines = lines[:4]
    for coin in ([] if card_only else coins or []):   # other Kalshi crypto underlyings (kdata/underlying.CRYPTO), same tests as DOGE
        product = underlying.CRYPTO.get(coin, f"{coin}-USD")
        try:
            d = underlying.coinbase(product, 86400, now - timedelta(days=days), now, get)
            lines += section_prices(coin, f"Coinbase {product} daily candles", d, [1], [7], "day")[0]
        except Exception as e:
            log.warning("%s failed: %s", coin, e)
            lines += [f"## {coin}", "", f"failed: {e}", ""]
    if coins and coins_only:
        return "\n".join(lines)
    if card is not None:
        z = card_z(card)
        lines += ["## Card spend (Carbon Arc monthly YoY)", "",
                  f"{len(z):,} company-months; each month vs the average of the 3 before it, in SDs of the 12 before "
                  "it (the screen's rest-of-month model before any days are in).", ""]
        lines += table("Month vs strike k SD from the 3-month level", tail_rows(z, -z, "at"))
        df_t = fit_t(z)
        if df_t is not None:
            lines += [f"Student-t fit: **{'normal' if math.isinf(df_t) else f'{df_t:g} degrees of freedom'}**.", ""]
        if card_only:
            return "\n".join(lines)
    try:
        w, src = wti_daily(now, get, client)
        if w is None or len(w) < MIN_WINDOW + 5:
            lines += ["## WTI", "", "no usable history (Yahoo refused; set EIA_API_KEY for EIA's daily series)", ""]
        else:
            lines += section_prices("WTI", src, w, [1, 5], [5, 20], "trading day")[0]
    except Exception as e:
        log.warning("WTI failed: %s", e)
        lines += ["## WTI", "", f"failed: {e}", ""]
    try:
        hist = youtube.kalshi_history(client or Client())
        z = views_z(hist)
        lines += ["## YouTube daily views", "",
                  f"Kalshi daily settles: {int((hist['kind'] == 'day').sum())} values, "
                  f"{hist[hist['kind'] == 'day']['code'].nunique()} artists; each value scored against the mean and "
                  f"SD of that artist's earlier values (at least 5).", ""]
        lines += table("Daily views vs strike k SD from the mean (KXYTVIEWSD)", tail_rows(z, -z, "at"))
        df_t = fit_t(z)
        if df_t is not None:
            lines += [f"Student-t fit: **{'normal' if math.isinf(df_t) else f'{df_t:g} degrees of freedom'}**.", ""]
    except Exception as e:
        log.warning("YouTube failed: %s", e)
        lines += ["## YouTube daily views", "", f"failed: {e}", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py calibrate")
    ap.add_argument("--days", type=int, default=1500, help="days of DOGE history (default 1500)")
    ap.add_argument("--out", help="also write the report to this file")
    ap.add_argument("--coins", default="", help="also test these Kalshi crypto underlyings, e.g. BTC,ETH,SOL,XRP")
    ap.add_argument("--coins-only", action="store_true", help="with --coins: skip WTI and YouTube")
    ap.add_argument("--card", action="store_true", help="also test card spend (Carbon Arc catalog for --date)")
    ap.add_argument("--card-only", action="store_true", help="only the card spend test")
    ap.add_argument("--date", help="Carbon Arc catalog date for --card (default today)")
    a = ap.parse_args(argv)
    coins = [c.strip().upper() for c in a.coins.split(",") if c.strip()]
    card = None
    if a.card or a.card_only:
        from . import carbonarc, store
        from .screen import load
        from .snapshot import today_ny
        dt = a.date or today_ny(datetime.now(timezone.utc))
        card = load(store.partition("underlying/carbonarc", dt, name="prisms.parquet"), True)
        if card is None:
            card = carbonarc.prism_rows(carbonarc.catalog())
    text = report(datetime.now(timezone.utc), a.days, coins=coins, coins_only=a.coins_only, card=card,
                  card_only=a.card_only)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
