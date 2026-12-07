"""Settled markets and their results for the watchlist series.

    python update.py settled [--push]

Pulls every settled market in each watchlist series from both sources (GET /historical/markets for markets
settled before the historical cutoff, GET /markets?status=settled for those after it), dedupes by ticker
(the live copy wins) and writes one file per settlement month:

    settled/markets/month=YYYY-MM/part.parquet

Each row has every API field (prices as floats) plus group, series_ticker, source and settled_at.

Note: the `previous_*` price fields on settled markets do not hold the last pre-close price (a first test
showed whole strike ladders "at 99c" losing), so they can't be used to measure how often 97c+ favorites
lose. That needs real price history (candlesticks), the optional check in the plan.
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

def rows_for(raw: list[dict], source: str, group: str, series: str) -> list[dict]:
    out = []
    for m in raw:
        r = parse_record(m)
        r.update(group=group, series_ticker=series, source=source)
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
    lines += [f"| {g} | {r["markets"]:,} | {r["first"]:%Y-%m-%d} | {r["last"]:%Y-%m-%d} |" for g, r in by.iterrows()]
    res = df["result"].fillna("").replace("", "none").value_counts()
    lines += ["", "Results: " + ", ".join(f"{k} {v:,}" for k, v in res.items())]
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
