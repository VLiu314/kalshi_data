"""Find Kalshi series by keyword, to build the watchlist.

    python -m kdata.find doge "wti" "view count" hormuz

Matches each keyword (case-insensitive) against the series ticker, title, category and tags, and for every
match shows how many markets are open now and one example. Output is markdown.
"""
from __future__ import annotations

import argparse
import logging
import shlex
import sys

from .client import Client

log = logging.getLogger("find")


def all_series(c: Client) -> list[dict]:
    return list(c.paginate("series", "series", limit=None))


def matches(s: dict, kw: str) -> bool:
    kw = kw.lower()
    hay = " ".join(str(s.get(k) or "") for k in ("ticker", "title", "category")) + " " + " ".join(s.get("tags") or [])
    return kw in hay.lower()


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("keywords", nargs="*")
    ap.add_argument("--query", default="", help="keywords in one shell-quoted string (used by the workflow)")
    ap.add_argument("--max", type=int, default=60, help="most series to look up per keyword")
    a = ap.parse_args(argv)
    a.keywords += shlex.split(a.query)
    if not a.keywords:
        ap.error("give at least one keyword")
    c = Client()
    series = all_series(c)
    out = [f"# Series search ({len(series):,} series on Kalshi)", ""]
    for kw in a.keywords:
        hits = [s for s in series if matches(s, kw)]
        out += [f"## `{kw}`: {len(hits)} series", "", "| series | title | category | frequency | open markets | example |",
                "| --- | --- | --- | --- | --- | --- |"]
        for s in hits[: a.max]:
            mk = list(c.markets(series_ticker=s["ticker"], status="open", limit=200, max_pages=1))
            ex = mk[0].get("title") or mk[0].get("ticker") if mk else ""
            out.append(f"| {s['ticker']} | {s.get('title', '')} | {s.get('category', '')} | {s.get('frequency', '')} | "
                       f"{len(mk)}{'+' if len(mk) == 200 else ''} | {ex} |")
        if len(hits) > a.max:
            out.append(f"| ... {len(hits) - a.max} more | | | | | |")
        out.append("")
    out.append(f"{c.calls} API calls.")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
