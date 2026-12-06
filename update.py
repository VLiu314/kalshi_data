#!/usr/bin/env python3
"""Entry point for scheduled and manual runs.

    python update.py smoke [--r2] [--count]
    python update.py find KEYWORD [KEYWORD ...]

Later PRs add: snapshot (daily watchlist), discover (weekly scan), settled, watch (near-close).
"""
from __future__ import annotations

import sys

COMMANDS = {"smoke": "kdata.smoke", "find": "kdata.find"}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        print(__doc__)
        return 2
    module = __import__(COMMANDS[argv[0]], fromlist=["main"])
    return module.main(argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
