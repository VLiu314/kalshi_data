#!/usr/bin/env python3
"""Entry point for scheduled and manual runs.

    python update.py snapshot [--push] [--force]   # daily: watchlist series + orderbooks at 95c+
    python update.py discover [--push]             # weekly: 97c+ setups outside the watchlist
    python update.py settled [--push]              # weekly: settled markets and results in watchlist series
    python update.py watch [--push]                # hourly: markets closing within 48h; polls each one's last hour
    python update.py query "SQL" [--local]         # SQL over the R2 tables (views: see kdata/db.py)
    python update.py find KEYWORD [KEYWORD ...]    # search series to add to watchlist.toml
    python update.py smoke [--r2] [--count]        # live check of Kalshi and R2

Later PRs add: underlying data per series.
"""
from __future__ import annotations

import importlib
import sys

COMMANDS = {
    "snapshot": ("kdata.snapshot", "main"),
    "discover": ("kdata.snapshot", "main_discover"),
    "settled": ("kdata.settled", "main"),
    "watch": ("kdata.watch", "main"),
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
