"""Monthly rain paper run: log model odds against Kalshi's monthly rain markets. Places no bets.

    python update.py rain [--push] [--force]      # daily; does nothing after day 21 of the month
    python update.py rain --any-day               # try it on any day (nothing is uploaded without --push)
    python update.py rain --score 2027-01         # after the month settles: model vs Kalshi, and paper P&L

Month total = rain so far (NWS climate reports, the numbers Kalshi settles on, via the Iowa Environmental
Mesonet) + the ECMWF ensemble for the next 14 days (00Z run, free open data) + past years' rain for any days
after that. rain_model.json (station bias, forecast spread) and rain_history.parquet (daily rain 1990-2025,
hundredths of an inch) are frozen from the Dec 2026 backtest: changing them mid-run would spoil the test.

Three versions are logged side by side:
  p_yes       the original, as above; its test is days 14-21
  p_yes_long  the same, but days beyond 14 come from ECMWF's 46-day forecast mixed with past years
  p_yes_ai    p_yes_long with ECMWF's AI ensemble averaged into the first 14 days
The last two read free copies kept by dynamical.org. If one can't be read its column is empty that day, and the
original is still logged. Their settings are frozen in rain_extra.json.

The rules were set before the first paper month and are not to be tuned on it:
  - a paper bet is the first day a market's edge is above MIN_EDGE after the taker fee, once per market;
  - PASS = those bets average at least PASS_CENTS per contract AND the model's Brier score beats Kalshi's.

Writes paper/rain/dt=YYYY-MM-DD/part.parquet, one row per market.
"""
from __future__ import annotations

import argparse
import calendar
import io
import json
import logging
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from . import http, remote, store
from .client import Client, best_asks, book_levels, to_float
from .snapshot import all_series, today_ny, upload

log = logging.getLogger("rain")

HERE = Path(__file__).resolve().parent
ECMWF = "https://storage.googleapis.com/ecmwf-open-data"
IEM = "https://mesonet.agron.iastate.edu/geojson/cli.py"
TABLE = "paper/rain"
ARCHIVES = {
    "long": ("dynamical-ecmwf-ifs-subs", "ecmwf-ifs-subs-forecast-46-day-daily-1-5-degree/v0.1.0.icechunk"),
    "ai": ("dynamical-ecmwf-aifs-ens", "ecmwf-aifs-ens-forecast/v0.1.0.icechunk"),
}

WINDOW = range(1, 22)       # days of the month the run covers
EARLY, LATE = range(1, 14), range(14, 22)       # scored separately; the original model's test is LATE
VERSIONS = {"p_yes": "original", "p_yes_long": "with 46-day forecast", "p_yes_ai": "with 46-day and AI forecasts"}
MAX_FORECAST_DAYS = 14
MIN_EDGE = 0.05             # dollars per contract, after the fee
MAX_SPREAD = 0.50
PASS_CENTS = 3.0
DRAWS = 8000
SHOCKS = np.array([-1.645, -1.036, -.674, -.385, -.126, .126, .385, .674, 1.036, 1.645])
SERIES_RE = re.compile(r"^KXRAIN\w*M$")
STATION_RE = re.compile(r"\bCLI([A-Z]{3})\b")


@lru_cache
def params() -> dict:
    return json.loads((HERE / "rain_model.json").read_text())


@lru_cache
def extra() -> dict:
    return json.loads((HERE / "rain_extra.json").read_text())


@lru_cache
def history() -> pd.DataFrame:
    df = pd.read_parquet(HERE / "rain_history.parquet")
    return df.set_index(pd.to_datetime(df.pop("date"))).astype("float64") / 100


# ---- the model ----

def past_sums(station: str, start: date, days: int) -> np.ndarray:
    """Total rain in the `days` days from `start`'s month and day, in each past year with complete data."""
    s, out = history()[station], []
    for y in range(1990, 2026):
        try:
            a = pd.Timestamp(start.replace(year=y))
        except ValueError:      # Feb 29
            a = pd.Timestamp(y, 2, 28)
        v = s.loc[a:a + pd.Timedelta(days=days - 1)]
        if len(v) == days and v.notna().all():
            out.append(v.sum())
    return np.array(out)


def total_draws(station: str, today: date, mtd: float, members: np.ndarray, rng=None) -> np.ndarray:
    """Simulated month totals. `mtd` = rain through yesterday; `members` = each ensemble member's rain (inches)
    from today for min(14, days left) days."""
    rng = rng or np.random.default_rng(0)
    p = params()
    left = calendar.monthrange(today.year, today.month)[1] - today.day + 1
    h = min(MAX_FORECAST_DAYS, left)
    use_past, past, fc = _first_days(station, today, h, members, p, p["stations"][station]["bias"], rng)
    rain = np.where(use_past, past, fc)
    if left > h:
        rain = rain + rng.choice(past_sums(station, today + timedelta(days=h), left - h), DRAWS)
    return mtd + rain


def _spread(members: np.ndarray, bias: float, spread: float) -> np.ndarray:
    return ((members * bias)[:, None] * np.exp(spread * SHOCKS - spread ** 2 / 2)).ravel()


def _first_days(station, today, h, members, p, bias, rng):
    weight = np.interp(h, p["horizons"], p["history_weight"])
    fc = _spread(members, bias, np.interp(h, p["horizons"], p["spread"]))
    return rng.random(DRAWS) < weight, rng.choice(past_sums(station, today, h), DRAWS), rng.choice(fc, DRAWS)


def total_draws_plus(station: str, today: date, mtd: float, members: np.ndarray, tail: np.ndarray | None,
                     ai: np.ndarray | None = None, rng=None) -> np.ndarray:
    """Like total_draws, with the 46-day members' rain after day 14 (`tail`, None if the month ends sooner) and,
    if given, the AI ensemble's rain for the first days (`ai`)."""
    rng = rng or np.random.default_rng(0)
    p, x = params(), extra()
    left = calendar.monthrange(today.year, today.month)[1] - today.day + 1
    h = min(MAX_FORECAST_DAYS, left)
    use_past, past, fc = _first_days(station, today, h, members, p, p["stations"][station]["bias"], rng)
    if ai is not None:
        draws = _spread(ai, x["ai"]["bias"][station], np.interp(h, x["ai"]["horizons"], x["ai"]["spread"]))
        fc = np.where(rng.random(DRAWS) < 0.5, rng.choice(draws, DRAWS), fc)
    rain = np.where(use_past, past, fc)
    if left > h:
        t, n = x["long"], left - h
        weight = np.interp(n, t["horizons"], t["history_weight"])
        draws = _spread(tail, t["bias"][station], np.interp(n, t["horizons"], t["spread"]))
        rain = rain + np.where(rng.random(DRAWS) < weight,
                               rng.choice(past_sums(station, today + timedelta(days=h), n), DRAWS),
                               rng.choice(draws, DRAWS))
    return mtd + rain


def chance_above(draws: np.ndarray, strike: float) -> float:
    return float(((np.round(draws, 2) > strike).sum() + 4) / (len(draws) + 8))


def fee(p: float) -> float:
    """Taker fee per contract on a large order (no per-order rounding), as in the backtest."""
    return 0.07 * p * (1 - p)


def decide(p_yes: float, bid: float | None, ask: float | None) -> tuple[str, float, float] | None:
    """(side, price paid, edge) if a side clears MIN_EDGE after the fee, else None. Same rule as the backtest."""
    if bid is None or ask is None or ask - bid > MAX_SPREAD:
        return None
    yes, no = p_yes - ask - fee(ask), bid - p_yes - fee(bid)
    if yes > MIN_EDGE and ask < 0.98:
        return "yes", ask, yes
    if no > MIN_EDGE and bid > 0.02:
        return "no", round(1 - bid, 4), no
    return None


def size_with_edge(book: dict, side: str, p_yes: float) -> float:
    """Contracts on offer at prices that still clear MIN_EDGE after the fee."""
    win = p_yes if side == "yes" else 1 - p_yes
    other = book_levels(book)["no" if side == "yes" else "yes"]
    return sum(n for bid, n in other if win - (1 - bid) - fee(1 - bid) > MIN_EDGE)


# ---- forecast ----

def _tp_messages(run: date, step: int, get) -> dict[str, bytes]:
    """Ensemble member -> GRIB message of total precipitation since the start of the run."""
    d = f"{run:%Y%m%d}"
    base = f"{ECMWF}/{d}/00z/ifs/0p25/enfo/{d}000000-{step}h-enfo-ef"
    idx = [json.loads(x) for x in get(base + ".index").text.splitlines() if '"tp"' in x]
    idx = [x for x in idx if x.get("param") == "tp"]

    def one(x):
        a, n = x["_offset"], x["_length"]
        body = get(base + ".grib2", headers={"Range": f"bytes={a}-{a + n - 1}"}, timeout=60).content
        if len(body) != n:
            raise ValueError(f"short read of {base}: {len(body)} of {n} bytes")
        return str(x.get("number", "0")), body

    with ThreadPoolExecutor(8) as pool:
        return dict(pool.map(one, idx))


def _at_stations(msg: bytes, points: list[tuple[float, float]]) -> np.ndarray:
    """Bilinear values in inches at (lat, lon) points."""
    import eccodes as ec
    h = ec.codes_new_from_message(msg)
    try:
        g = {k: ec.codes_get(h, k) for k in ("Ni", "Nj", "longitudeOfFirstGridPointInDegrees",
                                             "latitudeOfFirstGridPointInDegrees", "iDirectionIncrementInDegrees", "units")}
        v = ec.codes_get_values(h).reshape(g["Nj"], g["Ni"])
    finally:
        ec.codes_release(h)
    dx, ni, out = g["iDirectionIncrementInDegrees"], g["Ni"], []
    for lat, lon in points:
        y = (g["latitudeOfFirstGridPointInDegrees"] - lat) / dx
        x = ((lon - g["longitudeOfFirstGridPointInDegrees"]) % 360) / dx
        i, j, f, k = int(y), int(x), y % 1, x % 1
        out.append((1 - f) * ((1 - k) * v[i, j] + k * v[i, (j + 1) % ni])
                   + f * ((1 - k) * v[i + 1, j] + k * v[i + 1, (j + 1) % ni]))
    return np.array(out) / (0.0254 if g["units"] == "m" else 25.4)


def forecast(today: date, days: int, get=http.get) -> dict[str, np.ndarray]:
    """Station -> each member's rain from about midnight today (06Z) over the next `days` days."""
    st = params()["stations"]
    points = [(s["lat"], s["lon"]) for s in st.values()]
    a, b = _tp_messages(today, 6, get), _tp_messages(today, 6 + 24 * days, get)
    members = sorted(set(a) & set(b))
    if len(members) < 40:
        raise ValueError(f"only {len(members)} ensemble members for {today}")
    rain = np.array([np.maximum(_at_stations(b[m], points) - _at_stations(a[m], points), 0) for m in members])
    return {s: rain[:, i] for i, s in enumerate(st)}


def _open_archive(name: str):
    import icechunk
    import xarray as xr
    bucket, prefix = ARCHIVES[name]
    repo = icechunk.Repository.open(icechunk.s3_storage(bucket=bucket, prefix=prefix, region="us-west-2", anonymous=True))
    return xr.open_zarr(repo.readonly_session("main").store, consolidated=False, chunks=None)


def archive_rain(ds, run: date, from_hour: int, to_hour: int) -> dict[str, np.ndarray]:
    """Station -> each member's rain (inches) between two lead times of `run`'s 00Z forecast, nearest grid point."""
    st = params()["stations"]
    at = np.flatnonzero(ds["init_time"].values == np.datetime64(run, "ns"))
    if not len(at):
        raise ValueError(f"no {run} run yet")
    hours = ds["lead_time"].values / np.timedelta64(1, "h")
    step = np.diff(hours, prepend=0)
    use = np.flatnonzero((hours > from_hour) & (hours <= to_hour))
    if not len(use) or hours[use[-1]] != to_hour or hours[use[0] - 1] != from_hour:
        raise ValueError(f"lead times {from_hour}-{to_hour}h not available")
    v = ds["precipitation_surface"].transpose("init_time", "lead_time", "ensemble_member", "latitude", "longitude")
    lat, lon = ds["latitude"].values, ds["longitude"].values

    def one(s):     # one station at a time: a many-point read decodes far more data and can run out of memory
        i = int(np.abs(lat - s["lat"]).argmin())
        j = int(np.abs((lon - s["lon"] + 180) % 360 - 180).argmin())
        x = v[int(at[0]), slice(int(use[0]), int(use[-1]) + 1), :, i, j].values.astype("float64")  # mm/s
        x = x[:, np.isfinite(x).all(axis=0)]
        if x.shape[1] < 40:
            raise ValueError(f"{run} run is incomplete")
        return np.maximum((x * step[use][:, None]).sum(axis=0) * 3600 / 25.4, 0)

    with ThreadPoolExecutor(6) as pool:
        return dict(zip(st, pool.map(one, st.values())))


def extra_forecasts(today: date, left: int) -> tuple[dict | None, dict | None, list[str]]:
    """(46-day rain after day 14, AI rain for the first days, problems). Never raises: the original must still run."""
    h, tail, ai, problems = min(MAX_FORECAST_DAYS, left), None, None, []
    if left > h:
        try:        # free copies come out two days after the run
            tail = archive_rain(_open_archive("long"), today - timedelta(days=2), 24 * (h + 2), 24 * (left + 2))
        except Exception as e:
            problems.append(f"46-day forecast: {type(e).__name__}: {e}")
    try:
        ai = archive_rain(_open_archive("ai"), today, 6, 6 + 24 * h)
    except Exception as e:
        problems.append(f"AI forecast: {type(e).__name__}: {e}")
    return tail, ai, problems


# ---- rain so far ----

def parse_cli(body: dict, day: date) -> dict[str, float]:
    """Station -> month-to-date rain from the climate reports for `day`. Skips afternoon preliminary reports
    (issued before the day was over) and missing values."""
    out = {}
    done = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1, hours=4)
    for f in body.get("features") or []:
        p = f.get("properties") or {}
        st = str(p.get("station") or "")
        issued = re.match(r"(\d{12})", str(p.get("product") or ""))
        if issued and datetime.strptime(issued[1], "%Y%m%d%H%M").replace(tzinfo=timezone.utc) < done:
            continue
        v = p.get("precip_month")
        v = 0.0 if str(v).strip().upper() == "T" else to_float(v)
        if v is not None and v >= 0 and len(st) == 4:
            out[st[1:]] = round(v, 2)       # a trace (0.0001) counts as zero
    return out


def rain_so_far(today: date, get=http.get) -> dict[str, float]:
    """Month-to-date rain through yesterday; {} on the 1st."""
    if today.day == 1:
        return {}
    day = today - timedelta(days=1)
    return parse_cli(get(IEM, params={"dt": day.isoformat()}, timeout=60).json(), day)


# ---- markets ----

def station_of(rules: str) -> str | None:
    m = STATION_RE.search(rules or "")
    if m:
        return m[1]
    return "NYC" if "Central Park" in (rules or "") else None


def month_markets(c: Client, today: date) -> list[dict]:
    """Open 'more than X inches this month' markets."""
    tag = f"-{today:%y%b}-".upper()
    out = []
    for s in sorted({x["ticker"] for x in all_series(c) if SERIES_RE.match(x["ticker"])}):
        out += [m for m in c.markets(series_ticker=s, status="open")
                if tag in m["ticker"] and m.get("strike_type") == "greater"]
    return out


def build(today: date, markets: list[dict], books: dict[str, dict], mtd: dict[str, float],
          fc: dict[str, np.ndarray], now: datetime, tail: dict | None = None, ai: dict | None = None) -> tuple[pd.DataFrame, dict[str, int]]:
    known, rows, skipped = params()["stations"], [], {}
    draws: dict[str, dict[str, np.ndarray]] = {}
    long_tail = calendar.monthrange(today.year, today.month)[1] - today.day + 1 > MAX_FORECAST_DAYS

    def skip(why):
        skipped[why] = skipped.get(why, 0) + 1

    for m in markets:
        st, strike = station_of(m.get("rules_primary")), to_float(m.get("floor_strike"))
        if st not in known:
            skip("city not in the model")
        elif today.day > 1 and st not in mtd:
            skip("no climate report yet")
        elif round(mtd.get(st, 0.0), 2) > strike:
            skip("already above the strike")
        else:
            so_far = mtd.get(st, 0.0)
            if st not in draws:
                draws[st] = {"p_yes": total_draws(st, today, so_far, fc[st])}
                if tail is not None or not long_tail:
                    t = tail[st] if tail is not None else None
                    draws[st]["p_yes_long"] = total_draws_plus(st, today, so_far, fc[st], t)
                    if ai is not None:
                        draws[st]["p_yes_ai"] = total_draws_plus(st, today, so_far, fc[st], t, ai[st])
            ps = {k: chance_above(draws[st][k], strike) if k in draws[st] else float("nan") for k in VERSIONS}
            p, book = ps["p_yes"], books.get(m["ticker"], {})
            a = best_asks(book)
            ask, bid = a["yes_ask"], None if a["no_ask"] is None else round(1 - a["no_ask"], 4)
            pick = decide(p, bid, ask)
            rows.append({
                "date": today.isoformat(), "priced_at": now.isoformat(timespec="seconds"), "ticker": m["ticker"],
                "event_ticker": m["event_ticker"], "station": st, "strike": strike, "mtd": so_far,
                "forecast_mean": float(fc[st].mean() * known[st]["bias"]), **ps, "yes_bid": bid, "yes_ask": ask,
                "yes_ask_size": a["yes_ask_size"], "no_ask_size": a["no_ask_size"],
                "side": pick and pick[0], "price": pick and pick[1], "edge": pick and pick[2],
                "size_with_edge": size_with_edge(book, pick[0], p) if pick else 0.0})
    return pd.DataFrame(rows), skipped


def past_days(month: str, before: str, use_r2: bool) -> pd.DataFrame:
    """Earlier paper rows of `month` (YYYY-MM), from data/ and R2."""
    frames = {}
    for p in sorted((store.DATA / TABLE).glob(f"dt={month}-*/part.parquet")):
        frames[p.parent.name] = pd.read_parquet(p)
    if use_r2:
        cfg = remote.config()
        s3 = remote.client(cfg)
        for rel in remote.list_objects(s3, cfg, f"{TABLE}/dt={month}-"):
            frames[rel.split("/")[-2]] = pd.read_parquet(io.BytesIO(remote.get_bytes(s3, cfg, rel)))
    keep = [f for k, f in sorted(frames.items()) if k < f"dt={before}"]
    return pd.concat(keep, ignore_index=True) if keep else pd.DataFrame()


# ---- scoring ----

def first_bets(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["side"].notna()].sort_values("date").drop_duplicates("ticker")


def as_version(df: pd.DataFrame, version: str, days: range) -> pd.DataFrame:
    """The rows of `days` with side, price and edge worked out from another version's odds."""
    df = df[pd.to_datetime(df["date"]).dt.day.isin(days)]
    if version == "p_yes" or df.empty:
        return df
    df = df[df[version].notna()].copy()
    num = lambda v: None if pd.isna(v) else float(v)
    picks = [decide(p, num(b), num(a)) for p, b, a in zip(df[version], df["yes_bid"], df["yes_ask"])]
    df["p_yes"] = df[version]
    for i, k in enumerate(("side", "price", "edge")):
        df[k] = pd.Series([x and x[i] for x in picks], index=df.index, dtype=object if i == 0 else "float64")
    return df


def score(df: pd.DataFrame, results: dict[str, str]) -> dict:
    """The pre-set test. `results`: ticker -> 'yes' | 'no'."""
    df = df[df["ticker"].isin(results)].copy()
    df["y"] = df["ticker"].map(results).eq("yes").astype(float)
    q = df.dropna(subset=["yes_bid", "yes_ask"])
    q = q[q["yes_ask"] - q["yes_bid"] <= MAX_SPREAD]
    mid = (q["yes_bid"] + q["yes_ask"]) / 2
    b = first_bets(df)
    won = b["y"].where(b["side"] == "yes", 1 - b["y"])
    pnl = 100 * (won - b["price"] - b["price"].map(fee)).astype(float)
    out = {"markets": int(df["ticker"].nunique()), "rows": len(q), "brier_kalshi": float(((mid - q["y"]) ** 2).mean()),
           "brier_model": float(((q["p_yes"] - q["y"]) ** 2).mean()), "bets": len(b), "won": int(won.sum()),
           "cents": float(pnl.mean()) if len(b) else float("nan"),
           "cities": int(b["station"].nunique()), "size": float(b["size_with_edge"].median()) if len(b) else 0.0}
    by_city = pnl.groupby(b["station"]).mean()
    out["cents_by_city"] = float(by_city.mean()) if len(b) else float("nan")
    out["passed"] = bool(out["cents"] >= PASS_CENTS and out["brier_model"] < out["brier_kalshi"])
    return out


def score_month(month: str, use_r2: bool) -> list[str]:
    df = past_days(month, "9999", use_r2)
    if df.empty:
        return [f"No paper rows for {month}."]
    c, res = Client(), {}
    for s in sorted({t.split("-")[0] for t in df["ticker"]}):
        for m in c.markets(series_ticker=s, status="settled"):
            if m.get("result") in ("yes", "no"):
                res[m["ticker"]] = m["result"]
    everything, df = df, as_version(df, "p_yes", LATE)
    if df.empty:
        return [f"No paper rows for days {LATE[0]}-{LATE[-1]} of {month}."]
    missing = sorted(set(df["ticker"]) - set(res))
    r = score(df, res)
    lines = [f"# Rain paper run {month}: {'PASS' if r['passed'] else 'FAIL'}" + (" (PARTIAL)" if missing else ""), "",
             f"Days logged: {df['date'].nunique()} ({df['date'].min()} to {df['date'].max()}).",
             f"{r['markets']} settled markets, {len(missing)} not settled yet.", "",
             "| | Result | Needed |", "| --- | --- | --- |",
             f"| Average per contract, after fees | {r['cents']:+.1f}c | {PASS_CENTS:.0f}c or more |",
             f"| Error score, model vs Kalshi | {r['brier_model']:.4f} vs {r['brier_kalshi']:.4f} | model lower |", "",
             f"{r['bets']} paper bets in {r['cities']} cities, {r['won']} won; each city weighted equally: "
             f"{r['cents_by_city']:+.1f}c. Median size with an edge: {r['size']:,.0f} contracts.", "",
             "All versions, by part of the month. The verdict above is the original model on days 14-21.", "",
             "| Version | Days | Bets | Per contract | Error, model vs Kalshi | Verdict |",
             "| --- | --- | --- | --- | --- | --- |"]
    for v, name in VERSIONS.items():
        for days in (LATE, EARLY):
            part = as_version(everything, v, days) if v in everything else everything.iloc[:0]
            part = part[part["ticker"].isin(res)]
            if len(part):
                x = score(part, res)
                lines.append(f"| {name} | {days[0]}-{days[-1]} | {x['bets']} | {x['cents']:+.1f}c | "
                             f"{x['brier_model']:.4f} vs {x['brier_kalshi']:.4f} | {'pass' if x['passed'] else 'fail'} |")
    b = first_bets(df[df["ticker"].isin(res)])
    lines += ["", "| Date | Market | Side | Price | Model | Result |", "| --- | --- | --- | --- | --- | --- |"]
    for x in b.itertuples():
        lines.append(f"| {x.date} | {x.ticker} | {x.side.upper()} | {x.price:.2f} | "
                     f"{x.p_yes if x.side == 'yes' else 1 - x.p_yes:.2f} | {'won' if res[x.ticker] == x.side else 'lost'} |")
    return lines


# ---- command ----

def summary(today: date, df: pd.DataFrame, skipped: dict[str, int], earlier: set[str]) -> list[str]:
    lines = [f"# Rain paper run {today} (no bets are placed)", "",
             f"{len(df)} markets priced in {df['station'].nunique() if len(df) else 0} cities. Skipped: "
             + (", ".join(f"{n} {why}" for why, n in sorted(skipped.items())) or "none") + "."]
    if len(df) and df["side"].notna().any():
        lines += ["", "| Market | Side | Price | Model | Edge | Contracts with an edge | New? |",
                  "| --- | --- | --- | --- | --- | --- | --- |"]
        for x in df[df["side"].notna()].sort_values("edge", ascending=False).itertuples():
            win = x.p_yes if x.side == "yes" else 1 - x.p_yes
            lines.append(f"| {x.ticker} | {x.side.upper()} | {x.price:.2f} | {win:.2f} | {100 * x.edge:+.1f}c | "
                         f"{x.size_with_edge:,.0f} | {'' if x.ticker in earlier else 'new'} |")
    else:
        lines += ["", "No market has an edge above 5c today."]
    return lines


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py rain")
    ap.add_argument("--push", action="store_true", help="save to R2, and read earlier days from it")
    ap.add_argument("--force", action="store_true", help="redo today even if it is already saved")
    ap.add_argument("--any-day", action="store_true", help="run after day 21 too")
    ap.add_argument("--score", metavar="YYYY-MM", help="score a finished month")
    ap.add_argument("--local", action="store_true", help="with --score: only read data/, not R2")
    a = ap.parse_args(argv)
    if a.score:
        print("\n".join(score_month(a.score, not a.local)))
        return 0
    now = datetime.now(timezone.utc)
    today = date.fromisoformat(today_ny(now))
    if today.day not in WINDOW and not a.any_day:
        print(f"Rain paper run: nothing to do on day {today.day} (runs on days {WINDOW[0]}-{WINDOW[-1]}).")
        return 0
    rel = store.partition(TABLE, today.isoformat())
    if a.push and not a.force:
        cfg = remote.config()
        if remote.list_objects(remote.client(cfg), cfg, rel):
            print(f"Rain paper run {today}: already saved.")
            return 0
    left = calendar.monthrange(today.year, today.month)[1] - today.day + 1
    fc = forecast(today, min(MAX_FORECAST_DAYS, left))
    tail, ai, problems = extra_forecasts(today, left)
    mtd = rain_so_far(today)
    c = Client()
    markets = month_markets(c, today)
    books = {b["ticker"]: b for b in c.orderbooks([m["ticker"] for m in markets])}
    df, skipped = build(today, markets, books, mtd, fc, datetime.now(timezone.utc), tail, ai)
    if df.empty:
        raise SystemExit(f"rain: no market could be priced ({len(markets)} open markets, {len(mtd)} climate reports; "
                         f"skipped {skipped})")
    earlier = past_days(f"{today:%Y-%m}", today.isoformat(), a.push)
    if len(earlier):
        part = LATE if today.day in LATE else EARLY
        earlier = as_version(earlier, "p_yes", part)
    seen = set(first_bets(earlier)["ticker"]) if len(earlier) else set()
    store.write_parquet(df, store.DATA / rel)
    if a.push:
        upload([rel])
    print("\n".join(summary(today, df, skipped, seen) + [""] + [f"Not logged today: {p}" for p in problems]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
