"""Load watchlist.toml and resolve it to series tickers."""
from __future__ import annotations

import tomllib
from pathlib import Path

from . import store

PATH = store.ROOT / "watchlist.toml"


def load(path: Path | None = None) -> list[dict]:
    with open(path or PATH, "rb") as f:
        return tomllib.load(f).get("group", [])


def resolve(groups: list[dict], series: list[dict]) -> dict[str, str]:
    """series ticker -> group name. Exact tickers are kept even if the series list lacks them."""
    out: dict[str, str] = {}
    for g in groups:
        for t in g.get("series", []):
            out.setdefault(t, g["name"])
        pats = [p.lower() for p in g.get("title_contains", [])]
        if pats:
            for s in series:
                title = (s.get("title") or "").lower()
                if any(p in title for p in pats):
                    out.setdefault(s["ticker"], g["name"])
    return out
