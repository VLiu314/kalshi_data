"""Daily watchlist snapshot and weekly discovery scan.

    python update.py snapshot [--push] [--force] [--dry-run]   # watchlist series, once a day
    python update.py discover [--push]                          # everything else, once a week

snapshot writes (dt = the date in New York):
    ref/series.parquet                              every Kalshi series (category, frequency, fees, sources)
    ref/events/dt=YYYY-MM-DD/part.parquet           open events in watchlist series
    snapshots/markets/dt=YYYY-MM-DD/part.parquet    every open market in watchlist series, all API fields
                                                    + group, fav_side / fav_ask / fav_ask_size, snapshot_ts
    snapshots/orderbooks/dt=YYYY-MM-DD/part.parquet full books for markets whose favorite side asks >= 95c
discover writes:
    discovery/dt=YYYY-MM-DD/part.parquet            open markets outside the watchlist (no combos, no sports)
                                                    whose favorite side asks 97-99c with size behind it
Both print a markdown summary (the workflow appends it to the job summary).
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from . import remote, store, validate, watchlist
from .client import Client, parse_record
from .markets import book_rows, market_rows

log = logging.getLogger("snapshot")

NY = ZoneInfo("America/New_York")
BOOK_MIN = 0.95      # pull full orderbooks at or above this favorite-side ask
SETUP_MIN = 0.97     # what counts as a 97c+ setup in the summaries
DISCOVER_HOURS = 14 * 24   # discovery summary ranks setups closing within this window
EXCLUDE_CATEGORIES = {"Sports"}


def today_ny(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(NY).strftime("%Y-%m-%d")


def all_series(c: Client) -> list[dict]:
    return list(c.paginate("series", "series", limit=None))


def series_frame(series: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([parse_record(s) for s in series])


def _hours_to_close(df: pd.DataFrame, now: datetime) -> pd.Series:
    close = pd.to_datetime(df.get("close_time"), utc=True, errors="coerce")
    return (close - pd.Timestamp(now)).dt.total_seconds() / 3600


def _write(df: pd.DataFrame, rel: str, written: list[str]) -> None:
    store.write_parquet(df, store.DATA / rel)
    written.append(rel)


def upload(rels: list[str]) -> None:
    cfg = remote.config()
    s3 = remote.client(cfg)
    for rel in rels:
        remote.put_bytes(s3, cfg, rel, (store.DATA / rel).read_bytes())
    log.info("uploaded %d files to r2://%s", len(rels), cfg["R2_BUCKET"])


def already_done(dt: str) -> bool:
    cfg = remote.config()
    return bool(remote.list_objects(remote.client(cfg), cfg, store.partition("snapshots/markets", dt)))


def setups_table(df: pd.DataFrame, n: int = 25) -> list[str]:
    """Markdown table of 97c+ setups, soonest close first."""
    s = df[df["fav_ask"].fillna(0) >= SETUP_MIN].sort_values("hours_to_close").head(n)
    if s.empty:
        return ["No markets at 97c or more.", ""]
    lines = ["| ticker | side | ask | size at ask | closes in (h) |", "| --- | --- | --- | --- | --- |"]
    for _, r in s.iterrows():
        size = f"{r['fav_ask_size']:,.0f}" if r["fav_ask_size"] >= 10 else f"{r['fav_ask_size']:.2f}"
        lines.append(f"| {r['ticker']} | {r['fav_side']} | {r['fav_ask']:.2f} | {size} | "
                     f"{r['hours_to_close']:,.1f} |")
    return lines + [""]


# ---- daily snapshot ----

def snapshot(c: Client, dt: str, now: datetime, prev_markets: int | None = None) -> tuple[list[str], list[str]]:
    written: list[str] = []
    series = all_series(c)
    _write(series_frame(series), "ref/series.parquet", written)
    wl = watchlist.resolve(watchlist.load(), series)
    known = {s["ticker"] for s in series}
    missing = sorted(t for t in wl if t not in known)

    mk, ev = [], []
    for t, group in sorted(wl.items()):
        if t in missing:
            continue
        rows = list(c.markets(series_ticker=t, status="open"))
        if rows:
            mk.append(market_rows(rows, group=group, series_ticker=t))
        ev += [dict(parse_record(e), group=group) for e in c.events(series_ticker=t, status="open")]

    ts = now.isoformat()
    markets = pd.concat(mk, ignore_index=True) if mk else pd.DataFrame(columns=["ticker", "fav_ask"])
    markets["snapshot_ts"] = ts
    _write(markets, store.partition("snapshots/markets", dt), written)
    if ev:
        _write(pd.DataFrame(ev).assign(snapshot_ts=ts), store.partition("ref/events", dt), written)

    cand = markets[markets["fav_ask"].fillna(0) >= BOOK_MIN]["ticker"].tolist()
    books = book_rows(c.orderbooks(cand), snapshot_ts=ts) if cand else book_rows([], snapshot_ts=ts)
    _write(books, store.partition("snapshots/orderbooks", dt), written)

    problems = validate.check_snapshot(markets, books, cand, prev_markets)
    snapshot.last = {"markets": len(markets), "orderbooks": len(cand), "problems": problems}
    markets["hours_to_close"] = _hours_to_close(markets, now) if len(markets) else []
    lines = [f"# Watchlist snapshot {dt}", "",
             f"{len(wl)} watchlist series, {len(markets):,} open markets, {len(cand)} orderbooks (95c+), "
             f"{c.calls} API calls.", ""]
    if problems:
        lines += ["**Checks failed:**", ""] + [f"- {p}" for p in problems] + [""]
    if missing:
        lines += [f"Not found on Kalshi (check the ticker): {', '.join(missing)}", ""]
    if len(markets):
        g = markets.assign(setup=markets["fav_ask"].fillna(0) >= SETUP_MIN).groupby("group").agg(
            series=("series_ticker", "nunique"), open_markets=("ticker", "size"), at_97c_plus=("setup", "sum"))
        lines += ["| group | series | open markets | at 97c+ |", "| --- | --- | --- | --- |"]
        lines += [f"| {k} | {r.series} | {r.open_markets:,} | {r.at_97c_plus:,} |" for k, r in g.iterrows()]
        lines += ["", "## 97c+ setups, soonest close first", ""] + setups_table(markets)
    return written, lines


snapshot.last = {}


# ---- weekly discovery ----

def discover(c: Client, dt: str, now: datetime) -> tuple[list[str], list[str]]:
    written: list[str] = []
    series = all_series(c)
    cat = {s["ticker"]: s.get("category") or "" for s in series}
    title = {s["ticker"]: s.get("title") or "" for s in series}
    wl = set(watchlist.resolve(watchlist.load(), series))

    rows = []
    for m in c.markets(status="open", mve_filter="exclude"):
        st = (m.get("event_ticker") or "").split("-")[0]
        if st in wl or cat.get(st) in EXCLUDE_CATEGORIES:
            continue
        rows.append(m)
    df = market_rows(rows)
    if len(df):
        df["series_ticker"] = df["event_ticker"].str.split("-").str[0]
        df = df[df["fav_ask"].fillna(0) >= SETUP_MIN].copy()
        df["category"] = df["series_ticker"].map(cat)
        df["hours_to_close"] = _hours_to_close(df, now)
    df["snapshot_ts"] = now.isoformat()
    _write(df, store.partition("discovery", dt), written)

    lines = [f"# Discovery scan {dt}", "",
             f"{len(rows):,} open markets outside the watchlist (no combos, no sports); {len(df):,} at 97-99c "
             f"with size. {c.calls} API calls.", ""]
    soon = df[df["hours_to_close"] <= DISCOVER_HOURS] if len(df) else df
    if len(soon):
        g = (soon.groupby("series_ticker")
               .agg(markets=("ticker", "size"), contracts_at_ask=("fav_ask_size", "sum"),
                    median_hours=("hours_to_close", "median"), category=("category", "first"))
               .sort_values("contracts_at_ask", ascending=False).head(30))
        lines += [f"Top series closing within {DISCOVER_HOURS // 24} days, by contracts available at the ask "
                  f"({len(soon):,} markets; all {len(df):,} are in the file):", "",
                  "| series | title | category | markets | contracts at ask | median hours to close |",
                  "| --- | --- | --- | --- | --- | --- |"]
        lines += [f"| {k} | {title.get(k, '')} | {r.category} | {r.markets} | {r.contracts_at_ask:,.0f} | "
                  f"{r.median_hours:,.0f} |" for k, r in g.iterrows()]
    return written, lines


def main(argv=None, command: str = "snapshot") -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog=f"update.py {command}")
    ap.add_argument("--push", action="store_true", help="upload the files to R2")
    ap.add_argument("--force", action="store_true", help="run even if today's snapshot is already in R2")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    dt = today_ny(now)
    if command == "snapshot" and a.push and not a.force and already_done(dt):
        print(f"Snapshot for {dt} is already in R2; nothing to do (use --force to redo it).")
        return 0
    c = Client()
    if command == "snapshot":
        written, lines = snapshot(c, dt, now, validate.previous_count(dt) if a.push else None)
        extra = snapshot.last
    else:
        written, lines = discover(c, dt, now)
        extra = {}
    if a.push:
        upload(written)
    store.write_json({"command": command, "dt": dt, "finished": datetime.now(timezone.utc), "files": written,
                      "api_calls": c.calls, **extra}, store.DATA / f"state/runs/{command}-{dt}.json")
    if a.push:
        upload([f"state/runs/{command}-{dt}.json"])
    print("\n".join(lines))
    return 1 if extra.get("problems") else 0


def main_discover(argv=None) -> int:
    return main(argv, command="discover")


if __name__ == "__main__":
    sys.exit(main())
