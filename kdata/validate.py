"""Sanity checks on a snapshot. Each returns a list of problems (empty = fine)."""
from __future__ import annotations

import json
import logging

import pandas as pd

from . import remote

log = logging.getLogger("validate")

MAX_DROP = 0.5   # flag if today's market count is under half of the previous run's


def check_snapshot(markets: pd.DataFrame, books: pd.DataFrame, candidates: list[str],
                   prev_markets: int | None) -> list[str]:
    problems = []
    if markets.empty:
        problems.append("no open markets in any watchlist series")
    if "ticker" in markets and markets["ticker"].duplicated().any():
        dups = markets.loc[markets["ticker"].duplicated(), "ticker"].unique()[:5]
        problems.append(f"duplicate tickers: {', '.join(dups)}")
    for col in ("yes_bid_dollars", "yes_ask_dollars", "no_bid_dollars", "no_ask_dollars", "fav_ask"):
        if col in markets:
            bad = markets[(markets[col] < 0) | (markets[col] > 1)]
            if len(bad):
                problems.append(f"{len(bad)} rows with {col} outside 0-1")
    if candidates:
        got = set(books["ticker"]) if len(books) else set()
        missing = [t for t in candidates if t not in got]
        if len(missing) > len(candidates) / 2:
            problems.append(f"orderbooks missing for {len(missing)} of {len(candidates)} markets at 95c+")
    if prev_markets and len(markets) < prev_markets * MAX_DROP:
        problems.append(f"open markets fell from {prev_markets:,} to {len(markets):,} since the previous run")
    return problems


def previous_count(dt: str) -> int | None:
    """Market count from the latest snapshot run before `dt`, read from R2 (None if unavailable)."""
    try:
        cfg = remote.config()
        s3 = remote.client(cfg)
        runs = sorted(k for k in remote.list_objects(s3, cfg, "state/runs/snapshot-") if k < f"state/runs/snapshot-{dt}")
        if not runs:
            return None
        return json.loads(remote.get_bytes(s3, cfg, runs[-1])).get("markets")
    except Exception as e:  # a check helper must never break the run
        log.warning("could not read the previous run: %s", e)
        return None
