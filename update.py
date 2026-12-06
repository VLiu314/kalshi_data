#!/usr/bin/env python3
"""Entry point for scheduled and manual runs.

    python update.py snapshot [--push] [--force]   # daily: watchlist series + orderbooks at 95c+
    python update.py discover [--push]             # weekly: 97c+ setups outside the watchlist
    python update.py find KEYWORD [KEYWORD ...]    # search series to add to watchlist.toml
    python update.py smoke [--r2] [--count]        # live check of Kalshi and R2

Later PRs add: settled, watch (near-close).
"""
from __future__ import annotations

import importlib
import sys

COMMANDS = {
    "snapshot": ("kdata.snapshot", "main"),
    "discover": ("kdata.snapshot", "main_discover"),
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
