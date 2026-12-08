"""Underlying prices for the watchlist series, and a simple model of how likely each market's favorite side is.

    python update.py underlying [--push]

Fetches (free, no keys), writes underlying/bars/dt=YYYY-MM-DD/part.parquet (symbol, interval, ts, open, high,
low, close, source):
    DOGE  Coinbase Exchange DOGE-USD candles: hourly for the last 35 days, daily for the last 400.
          Kalshi settles on CF Benchmarks' DOGE index (per-minute values, top/bottom 20% trimmed), which
          Coinbase feeds into; Coinbase's raw hourly high/low runs slightly wider than that index.
    WTI   ICE front-month daily settles taken from Kalshi itself: every settled KXWTI market carries the settle
          as expiration_value (back to Kalshi's historical cutoff, ~2 months). Today's level is implied from the
          next open KXWTI event (strike where YES mid crosses 50c). Yahoo CL=F is the fallback (it refuses
          GitHub's servers most of the time; Stooq and FRED did too).

`annotate(markets, bars, now)` adds to each market: underlying, spot, extreme (the high or low since the
market opened, for "ever above/below" markets), vol (daily, 60 days), days_left, sd_away (log distance from
spot to the strike in standard deviations over the time left) and p_fav (model chance the favorite side wins:
lognormal, zero drift; reflection principle for "ever above/below"; the loss chance is floored at the rate
history showed for that strike distance, kdata/tails.py). It is a rough guide, not a price.
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import math
import re
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from . import http, store, tails
from .client import Client, to_float
from .snapshot import today_ny, upload

log = logging.getLogger("underlying")

# series -> (underlying, mode). mode: "at" = value on a date, "max"/"min" = ever above/below during the period
SERIES = {
    "KXDOGEMAXMON": ("DOGE", "max"), "KXDOGEMAXY": ("DOGE", "max"),
    "KXDOGEMINMON": ("DOGE", "min"), "KXDOGEMINY": ("DOGE", "min"),
    "KXWTIMAX": ("WTI", "max"), "KXWTIMIN": ("WTI", "min"),
    "KXWTI": ("WTI", "at"), "KXWTIW": ("WTI", "at"),
}
# Kalshi crypto series -> Coinbase product. Kalshi settles on CF Benchmarks' real-time indexes (a 60-second average
# at the stated time, or a trimmed mean for the monthly highs/lows); Coinbase is one of their inputs and tracks
# them closely. BNB and HYPE have no Coinbase market, so they stay unmodeled.
CRYPTO = {"BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD", "DOGE": "DOGE-USD",
          "SHIBA": "SHIB-USD"}
_CRYPTO_SERIES = re.compile(r"^KX(BTC|ETH|SOL|XRP|DOGE|SHIBA)(D|E|EVENT|MAXMON|MINMON|MAXY|MINY)?$")
VOL_DAYS = 60
COINBASE = "https://api.exchange.coinbase.com/products/{}/candles"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{}"
BROWSER_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"}


def series_info(series_ticker: str) -> tuple[str, str] | None:
    """(underlying, mode) for a series we model, e.g. KXBTCD -> ("BTC", "at"), KXETHMAXY -> ("ETH", "max")."""
    st = str(series_ticker or "").upper()
    if st in SERIES:
        return SERIES[st]
    m = _CRYPTO_SERIES.match(st)
    if not m:
        return None
    sym = "SHIB" if m[1] == "SHIBA" else m[1]
    suffix = m[2] or ""
    return sym, ("max" if suffix.startswith("MAX") else "min" if suffix.startswith("MIN") else "at")


def fmt_price(v: float) -> str:
    """Enough digits for any coin: 90,123.45 / 81.21 / 1.1399 / 0.10123 / 0.0000049."""
    if v is None or v != v:
        return ""
    if v >= 100:
        return f"{v:,.2f}"
    d = max(2, 3 - math.floor(math.log10(abs(v)))) if v else 2
    return f"{v:,.{d}f}"


# ---- fetch ----

def coinbase(product: str, granularity: int, start: datetime, end: datetime, get=http.get) -> pd.DataFrame:
    """Candles in chunks of 300 (the API's cap). Rows come back as [time, low, high, open, close, volume]."""
    rows, step = [], timedelta(seconds=granularity * 300)
    t = start
    while t < end:
        u = min(t + step, end)
        r = get(COINBASE.format(product), params={"granularity": granularity, "start": t.isoformat(),
                                                   "end": u.isoformat()})
        rows += r.json()
        t = u
    df = pd.DataFrame(rows, columns=["ts", "low", "high", "open", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="s", utc=True)
    return df.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def yahoo(symbol: str, rng: str = "2y", get=http.get) -> pd.DataFrame:
    body = get(YAHOO.format(symbol), params={"range": rng, "interval": "1d"}, headers=BROWSER_UA, tries=2).json()
    res = body["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    df = pd.DataFrame({"ts": pd.to_datetime(res["timestamp"], unit="s", utc=True), "open": q["open"],
                       "high": q["high"], "low": q["low"], "close": q["close"]})
    return df.dropna(subset=["close"]).reset_index(drop=True)


def kalshi_wti(c, now: datetime) -> pd.DataFrame:
    """WTI front-month settles straight from Kalshi: each settled KXWTI market carries ICE's settle as
    expiration_value (one value per trading day). Today's level is implied from the next open KXWTI event:
    the strike where the YES mid crosses 50c."""
    rows = {}
    for m in c.markets(series_ticker="KXWTI", status="settled"):
        v = to_float(m.get("expiration_value"))
        if v and m.get("close_time"):
            rows[m["event_ticker"]] = (m["close_time"], v)
    df = pd.DataFrame(rows.values(), columns=["ts", "close"])
    df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.normalize()
    df = df.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
    df["interval"] = "1d"
    imp = implied_level(list(c.markets(series_ticker="KXWTI", status="open")))
    if imp is not None:
        df = pd.concat([df, pd.DataFrame([{"ts": pd.Timestamp(now), "close": imp, "interval": "implied"}])],
                       ignore_index=True)
    df["open"] = df["high"] = df["low"] = df["close"]
    return df


def implied_level(markets: list[dict]) -> float | None:
    """Strike where YES mid crosses 0.5 in the soonest "above <strike>" event, interpolated linearly."""
    ms = [m for m in markets if m.get("strike_type") == "greater" and m.get("floor_strike") is not None]
    if not ms:
        return None
    first = min(m["event_ticker"] for m in ms if m.get("close_time") == min(x.get("close_time") for x in ms))
    pts = []
    for m in ms:
        if m["event_ticker"] != first:
            continue
        bid, ask = to_float(m.get("yes_bid_dollars")), to_float(m.get("yes_ask_dollars"))
        if bid is None or ask is None or ask <= 0:
            continue
        pts.append((float(m["floor_strike"]), (bid + ask) / 2))
    pts.sort()
    for (k0, p0), (k1, p1) in zip(pts, pts[1:]):
        if p0 >= 0.5 >= p1 and p0 != p1:
            return k0 + (p0 - 0.5) / (p0 - p1) * (k1 - k0)
    return None


def first_ok(sources, errors: list[str], label: str):
    """Try (name, fn) in order; return (df, name) from the first that works."""
    for name, fn in sources:
        try:
            df = fn()
            if len(df):
                return df, name
            raise ValueError("no rows")
        except Exception as e:
            log.warning("%s from %s failed: %s", label, name, e)
            errors.append(f"{label} ({name}): {e}")
    return None, None


def fetch(now: datetime, get=http.get, client=None) -> tuple[pd.DataFrame, list[str]]:
    frames, errors = [], []
    jobs = []
    for sym, product in {("SHIB" if k == "SHIBA" else k): v for k, v in CRYPTO.items()}.items():
        jobs.append((sym, "1h", [("coinbase", lambda p=product: coinbase(p, 3600, now - timedelta(days=35), now, get))]))
        jobs.append((sym, "1d", [("coinbase", lambda p=product: coinbase(p, 86400, now - timedelta(days=400), now,
                                                                          get))]))
    jobs.append(("WTI", None, [("kalshi KXWTI settles", lambda: kalshi_wti(client or Client(), now)),
                               ("yahoo CL=F", lambda: yahoo("CL=F", "2y", get))]))
    for sym, interval, sources in jobs:
        # one source failing must not sink the others or the screen
        df, src = first_ok(sources, errors, f"{sym} {interval or 'daily'}")
        if df is not None:
            df = df.assign(symbol=sym, source=src)
            if interval:
                df["interval"] = interval
            elif "interval" not in df:
                df["interval"] = "1d"
            frames.append(df)
    cols = ["symbol", "interval", "ts", "open", "high", "low", "close", "source"]
    bars = pd.concat(frames, ignore_index=True)[cols] if frames else pd.DataFrame(columns=cols)
    return bars, errors


# ---- model ----

def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def daily_vol(bars: pd.DataFrame, sym: str) -> float | None:
    d = bars[(bars["symbol"] == sym) & (bars["interval"] == "1d")].sort_values("ts")
    r = np.log(d["close"].astype(float)).diff().dropna().tail(VOL_DAYS)
    return float(r.std()) if len(r) >= 20 else None


def spot(bars: pd.DataFrame, sym: str) -> float | None:
    b = bars[bars["symbol"] == sym].sort_values("ts")
    return float(b["close"].iloc[-1]) if len(b) else None


def extreme(bars: pd.DataFrame, sym: str, mode: str, since: pd.Timestamp) -> float | None:
    """High (mode max) or low (mode min) since `since`. DOGE uses intraday hourly bars; WTI uses daily settles."""
    if sym == "WTI":
        d = bars[(bars["symbol"] == sym) & (bars["interval"] == "1d")]
        d = d[d["ts"].dt.normalize() >= since.normalize()]
        col = "close"
    else:
        h = bars[(bars["symbol"] == sym) & (bars["interval"] == "1h")]
        if len(h) and h["ts"].min() <= since:
            d, col = h[h["ts"] >= since], "high" if mode == "max" else "low"
        else:   # older than the hourly window: daily bars from the opening day
            d = bars[(bars["symbol"] == sym) & (bars["interval"] == "1d")]
            d, col = d[d["ts"] >= since.normalize()], "high" if mode == "max" else "low"
    if d.empty:
        return None
    return float(d[col].max() if mode == "max" else d[col].min())


def days_left(sym: str, now: pd.Timestamp, until: pd.Timestamp) -> float:
    """Calendar days for 24/7 DOGE; business days (settles still to come) for WTI."""
    if sym == "WTI":
        return float(np.busday_count(now.tz_convert("America/New_York").date(),
                                     until.tz_convert("America/New_York").date() + timedelta(days=1)))
    return max((until - now).total_seconds() / 86400, 0.0)


def p_yes(mode: str, strike_type: str, lo: float | None, hi: float | None, s: float, ext: float | None,
          sig_t: float) -> float | None:
    """Model probability of YES. lo/hi are Kalshi's floor_strike/cap_strike."""
    def above(k):   # P(X > k)
        if mode == "at":
            return 1.0 if sig_t == 0 and s > k else (0.0 if sig_t == 0 else _phi(math.log(s / k) / sig_t))
        if mode == "max":
            if (ext is not None and ext > k) or s > k:
                return 1.0
            return 0.0 if sig_t == 0 else min(1.0, 2 * (1 - _phi(math.log(k / s) / sig_t)))
        return None

    def below(k):   # P(X < k)
        if mode == "at":
            a = above(k)
            return None if a is None else 1 - a
        if mode == "min":
            if (ext is not None and ext < k) or s < k:
                return 1.0
            return 0.0 if sig_t == 0 else min(1.0, 2 * _phi(math.log(k / s) / sig_t))
        return None

    if strike_type in ("greater", "greater_or_equal") and lo is not None:
        return above(lo)
    if strike_type in ("less", "less_or_equal") and hi is not None:
        return below(hi)
    if strike_type == "between" and mode == "at" and lo is not None and hi is not None:
        return max(0.0, above(lo) - above(hi))
    return None


def _num(v) -> float | None:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def _strike_date(m) -> pd.Timestamp:
    """KXWTI/KXWTIW carry the settle date in custom_strike; everything else runs to close_time."""
    cs = m.get("custom_strike")
    if isinstance(cs, str) and "strike_date" in cs:
        try:
            return pd.Timestamp(json.loads(cs)["strike_date"]).tz_convert("UTC")
        except (ValueError, KeyError):
            pass
    return pd.Timestamp(m["close_time"]).tz_convert("UTC") if pd.notna(m.get("close_time")) else pd.NaT


def annotate(markets: pd.DataFrame, bars: pd.DataFrame | None, now: datetime) -> pd.DataFrame:
    cols = ["underlying", "spot", "extreme", "vol", "days_left", "sd_away", "p_fav", "p_curve", "strike", "basis"]
    df = markets.copy()
    for c in cols:
        df[c] = None
    if bars is None or bars.empty or df.empty:
        return df
    now_ts = pd.Timestamp(now)
    cache = {}
    for i, m in df.iterrows():
        st = m.get("series_ticker") or str(m.get("event_ticker", "")).split("-")[0]
        info = series_info(st)
        if not info:
            continue
        sym, mode = info
        if sym not in cache:
            cache[sym] = (spot(bars, sym), daily_vol(bars, sym))
        s, vol = cache[sym]
        if s is None:
            continue
        lo, hi = _num(m.get("floor_strike")), _num(m.get("cap_strike"))
        k = lo if lo is not None else hi
        until = _strike_date(m)
        if k is None or pd.isna(until):
            continue
        since = pd.Timestamp(m["open_time"]).tz_convert("UTC") if pd.notna(m.get("open_time")) else now_ts
        ext = extreme(bars, sym, mode, since) if mode in ("max", "min") else None
        t = days_left(sym, now_ts, until)
        sig_t = (vol or 0) * math.sqrt(t)
        py = p_yes(mode, str(m.get("strike_type")), lo, hi, s, ext, sig_t)
        df.at[i, "underlying"], df.at[i, "spot"], df.at[i, "extreme"] = sym, s, ext
        df.at[i, "vol"], df.at[i, "days_left"], df.at[i, "strike"] = vol, t, k
        df.at[i, "sd_away"] = abs(math.log(k / s)) / sig_t if sig_t > 0 and k > 0 else None
        if py is not None:
            pf = py if m.get("fav_side") == "yes" else 1 - py
            df.at[i, "p_curve"] = pf   # the lognormal curve alone, before the history floor
            # never claim a smaller loss chance than history showed at this strike distance (kdata/tails.py)
            df.at[i, "p_fav"] = tails.floor_fav(pf, df.at[i, "sd_away"], tails.price_table(sym, mode, k > s))
        f = fmt_price
        b = f"{sym} {f(s)}" + (f" ({'high' if mode == 'max' else 'low'} {f(ext)})" if ext is not None else "")
        sd = df.at[i, "sd_away"]
        df.at[i, "basis"] = b + (f", {sd:.1f} SD away" if sd is not None else "")
    return df


def describe(x) -> str:
    """One line for the screen, e.g. 'DOGE 0.1012 now, high since open 0.1180; strike 0.13 is 2.3 SD away;
    model: NO wins 98.9%'."""
    if getattr(x, "underlying", None) is None or pd.isna(x.underlying):
        return ""
    fmt = fmt_price
    parts = [f"{x.underlying} {fmt(x.spot)} now"]
    if x.extreme is not None and not pd.isna(x.extreme):
        mode = (series_info(str(x.series_ticker)) or ("", ""))[1]
        parts[0] += f", {'high' if mode == 'max' else 'low'} since open {fmt(x.extreme)}"
    sd = f" is {x.sd_away:.1f} SD away over {x.days_left:.1f} days" if x.sd_away is not None and not pd.isna(x.sd_away) else ""
    parts.append(f"strike {fmt(x.strike)}{sd}")
    if x.p_fav is not None and not pd.isna(x.p_fav):
        pct = ">99.9" if x.p_fav > 0.999 else f"{100 * x.p_fav:.1f}"
        parts.append(f"model: {str(x.fav_side).upper()} wins {pct}%")
    return "; ".join(parts)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py underlying")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--date", help="file the bars under this date instead of today (for testing a past screen)")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    dt = a.date or today_ny(now)
    bars, errors = fetch(now)
    rel = store.partition("underlying/bars", dt)
    store.write_parquet(bars, store.DATA / rel)
    if a.push:
        upload([rel])
    lines = [f"# Underlying prices {dt}", ""]
    for (sym, interval), g in bars.groupby(["symbol", "interval"]):
        lines.append(f"- {sym} {interval}: {len(g)} bars to {g['ts'].max():%Y-%m-%d %H:%M} UTC, last close "
                     f"{g.sort_values('ts')['close'].iloc[-1]:,.4f}, daily vol {daily_vol(bars, sym) or 0:.2%}")
    lines += [f"- failed: {e}" for e in errors]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
