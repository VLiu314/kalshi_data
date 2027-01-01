#!/usr/bin/env python3
"""Entry point for scheduled and manual runs.

    python update.py snapshot [--push] [--force]   # daily: watchlist series + orderbooks at 95c+
    python update.py discover [--push]             # weekly: 97c+ setups outside the watchlist
    python update.py settled [--push]              # weekly: settled markets and results in watchlist series
    python update.py underlying [--push]           # daily, before screen: DOGE (Coinbase) and WTI (Yahoo CL=F) bars
    python update.py youtube [--push]              # daily, before screen: artist daily views (Kalshi settles + YouTube API proxy)
    python update.py carbonarc [--push]            # daily, before screen: Carbon Arc Prisms (card spend settlement data)
    python update.py cardpaper [--push]           # daily: card spend model odds vs Kalshi, logged, no bets
    python update.py revisions [--explore]        # how far Carbon Arc revises months after Kalshi settles
    python update.py portwatch [--push]            # daily, before screen: IMF PortWatch chokepoint transits (Hormuz etc.)
    python update.py rain [--push]                 # daily, days 14-21: monthly rain paper run, logs odds, no bets
    python update.py calibrate [--out F]          # backtest: how often strikes k SD away were really crossed
    python update.py ranges [--sport nba --range 100-360]  # backtest: how often games land outside a wide range
    python update.py screen [--push]               # daily, after snapshot: email the 97c+ markets to watch today
    python update.py query "SQL" [--local]         # SQL over the R2 tables (views: see kdata/db.py)
    python update.py find KEYWORD [KEYWORD ...]    # search series to add to watchlist.toml
    python update.py smoke [--r2] [--count]        # live check of Kalshi and R2

"""
from __future__ import annotations

import importlib
import sys

COMMANDS = {
    "snapshot": ("kdata.snapshot", "main"),
    "discover": ("kdata.snapshot", "main_discover"),
    "settled": ("kdata.settled", "main"),
    "screen": ("kdata.screen", "main"),
    "calibrate": ("kdata.calibrate", "main"),
    "ranges": ("kdata.ranges", "main"),
    "underlying": ("kdata.underlying", "main"),
    "youtube": ("kdata.youtube", "main"),
    "carbonarc": ("kdata.carbonarc", "main"),
    "revisions": ("kdata.revisions", "main"),
    "cardpaper": ("kdata.cardpaper", "main"),
    "portwatch": ("kdata.portwatch", "main"),
    "rain": ("kdata.rain", "main"),
    "query": ("kdata.db", "main"),
    "find": ("kdata.find", "main"),
    "smoke": ("kdata.smoke", "main"),
}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        print(__doc__)
        return 2
    module, func = COMMANDS[argv[0]]
    return getattr(importlib.import_module(module), func)(argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
