"""Settled markets and their results for the watchlist series.

    python update.py settled [--push]

Pulls every settled market in each watchlist series from both sources (GET /historical/markets for markets
settled before the historical cutoff, GET /markets?status=settled for those after it), dedupes by ticker
(the live copy wins) and writes one file per settlement month:

    settled/markets/month=YYYY-MM/part.parquet

Each row has every API field (prices as floats) plus group, series_ticker, source, settled_at and
prev_fav_side / prev_fav_ask: the favorite side and its ask on the day before close, from the API's
previous_yes_ask / previous_yes_bid fields. That gives a first look at how often 97c+ favorites lose,
without pulling price history.
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone

import pandas as pd

from . import store, watchlist
from .client import Client, parse_record
from .snapshot import all_series, upload

log = logging.getLogger("settled")

SETUP_MIN = 0.97


def prev_favorite(r: dict) -> tuple[str | None, float | None]:
    """Favorite side and its ask on the previous day: YES ask = previous_yes_ask, NO ask = 1 - previous_yes_bid."""
    ya = r.get("previous_yes_ask_dollars")
    yb = r.get("previous_yes_bid_dollars")
    na = round(1 - yb, 4) if yb not in (None, 0) else None
    best = (None, None)
    for side, ask in (("yes", ya), ("no", na)):
        if ask is not None and 0 < ask < 1 and (best[1] is None or ask > best[1]):
            best = (side, ask)
    return best


def won(side: str | None, result: str | None) -> bool | None:
    if side is None or result not in ("yes", "no"):
        return None
    return side == result


def rows_for(raw: list[dict], source: str, group: str, series: str) -> list[dict]:
    out = []
    for m in raw:
        r = parse_record(m)
        side, ask = prev_favorite(r)
        r.update(group=group, series_ticker=series, source=source, prev_fav_side=side, prev_fav_ask=ask,
                 prev_fav_won=won(side, r.get("result")))
        out.append(r)
    return out


def pull(c: Client, wl: dict[str, str]) -> pd.DataFrame:
    rows: list[dict] = []
    for t, group in sorted(wl.items()):
        rows += rows_for(list(c.historical_markets(series_ticker=t)), "historical", group, t)
        rows += rows_for(list(c.markets(series_ticker=t, status="settled")), "live", group, t)
    if not rows:
        return pd.DataFrame(columns=["ticker", "settled_at", "month"])
    df = pd.DataFrame(rows)
    # the live copy is newer; keep it when a ticker shows up in both
    df["_order"] = (df["source"] == "live").astype(int)
    df = df.sort_values("_order").drop_duplicates("ticker", keep="last").drop(columns="_order")
    when = df["settlement_ts"] if "settlement_ts" in df else pd.Series(None, index=df.index)
    when = when.fillna(df.get("close_time"))
    df["settled_at"] = pd.to_datetime(when, utc=True, errors="coerce")
    df["month"] = df["settled_at"].dt.strftime("%Y-%m").fillna("unknown")
    return df.reset_index(drop=True)


def write(df: pd.DataFrame) -> list[str]:
    written = []
    for month, part in df.groupby("month"):
        rel = store.partition("settled/markets", month, key="month")
        store.write_parquet(part.drop(columns="month"), store.DATA / rel)
        written.append(rel)
    return written


def summary(df: pd.DataFrame, calls: int) -> list[str]:
    lines = [f"# Settled markets in watchlist series", "", f"{len(df):,} settled markets, {calls} API calls.", ""]
    if not len(df):
        return lines
    by = df.groupby("group").agg(markets=("ticker", "size"), first=("settled_at", "min"), last=("settled_at", "max"))
    lines += ["| group | settled markets | earliest | latest |", "| --- | --- | --- | --- |"]
    lines += [f"| {g} | {r.markets:,} | {r.first:%Y-%m-%d} | {r.last:%Y-%m-%d} |" for g, r in by.iterrows()]
    fav = df[(df["prev_fav_ask"].fillna(0) >= SETUP_MIN) & df["prev_fav_won"].notna()]
    if len(fav):
        lost = fav[~fav["prev_fav_won"].astype(bool)]
        lines += ["", "## Favorites at 97c+ the day before close", "",
                  f"{len(fav):,} markets had a side asking 97-99c on their last full day; {len(lost):,} of those "
                  f"lost ({len(lost) / len(fav):.1%}). Break-even at 97c is about 3% before fees.", "",
                  "| group | markets | lost | loss rate |", "| --- | --- | --- | --- |"]
        g = fav.assign(lost=~fav["prev_fav_won"].astype(bool)).groupby("group").agg(n=("ticker", "size"),
                                                                                     lost=("lost", "sum"))
        lines += [f"| {k} | {r.n:,} | {r.lost:,} | {r.lost / r.n:.1%} |" for k, r in g.iterrows()]
        if len(lost):
            lines += ["", "Losses:", "", "| ticker | side | ask | result |", "| --- | --- | --- | --- |"]
            lines += [f"| {r.ticker} | {r.prev_fav_side} | {r.prev_fav_ask:.2f} | {r.result} |"
                      for r in lost.sort_values("settled_at", ascending=False).head(25).itertuples()]
    return lines


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py settled")
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args(argv)
    c = Client()
    wl = watchlist.resolve(watchlist.load(), all_series(c))
    df = pull(c, wl)
    written = write(df)
    if a.push:
        upload(written)
    store.write_json({"command": "settled", "finished": datetime.now(timezone.utc), "markets": len(df),
                      "files": written, "api_calls": c.calls}, store.DATA / "state/runs/settled-latest.json")
    if a.push:
        upload(["state/runs/settled-latest.json"])
    print("\n".join(summary(df, c.calls)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
