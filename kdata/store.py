"""Paths and Parquet/JSON read/write helpers. All writes are atomic (tmp + rename).

`data/` is a local working copy with the same relative paths as the R2 bucket (see kdata/remote.py).

Layout (filled in by later PRs):

    ref/series.parquet                              series metadata incl. category and fee multiplier
    ref/events/dt=YYYY-MM-DD/part.parquet           open events in the watchlist, as of each day
    snapshots/markets/dt=YYYY-MM-DD/part.parquet    watchlist markets, once a day
    snapshots/orderbooks/dt=YYYY-MM-DD/part.parquet full books for watchlist markets at 95c+
    discovery/dt=YYYY-MM-DD/part.parquet            weekly scan of everything else
    intraday/dt=YYYY-MM-DD/part.parquet             near-close watcher polls
    settled/markets/month=YYYY-MM/part.parquet      settled markets and results
    state/*.json                                    cursors, run log
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("KALSHI_DATA_DIR") or ROOT / "data")
LOGS = ROOT / "logs"


def partition(table: str, dt: str, name: str = "part.parquet", key: str = "dt") -> str:
    """Relative path of one partition file, e.g. partition('snapshots/markets', '2026-12-06')."""
    return f"{table.strip('/')}/{key}={dt}/{name}"


def read_parquet(path: Path) -> pd.DataFrame | None:
    return pd.read_parquet(path) if path.exists() else None


def write_parquet(df: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, path)
    return path


def read_json(path: Path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def write_json(obj, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n")
    os.replace(tmp, path)
    return path
