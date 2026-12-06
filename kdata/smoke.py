"""End-to-end check that the pipeline can reach Kalshi and R2. Writes a markdown report to stdout.

    python -m kdata.smoke              # Kalshi only
    python -m kdata.smoke --r2         # + write/read/delete a test object in the bucket
    python -m kdata.smoke --count      # + page through every open market (combos excluded) and count them
"""
from __future__ import annotations

import argparse
import collections
import logging
import sys
import time
from datetime import datetime, timezone

from . import remote
from .client import Client, best_asks, parse_record

log = logging.getLogger("smoke")


def _ts(v) -> str:
    if v in (None, ""):
        return "n/a"
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return str(v)


def favorite_ask(m: dict, lo: float = 0.97) -> float | None:
    """The side's ask if it is in [lo, 0.99] with size behind it. An ask of 1.00 only means nobody bids the
    other side, so it is not a tradable 97c+ setup. NO ask size = YES bid size (same resting orders)."""
    for ask, size in ((m.get("yes_ask_dollars"), m.get("yes_ask_size_fp")),
                      (m.get("no_ask_dollars"), m.get("yes_bid_size_fp"))):
        if ask is not None and lo <= ask < 1.0 and (size or 0) > 0:
            return ask
    return None


def kalshi_section(c: Client, lines: list[str]) -> None:
    cut = c.cutoff()
    lines += ["## Kalshi", "", "Historical cutoff:", ""]
    for k, v in sorted(cut.items()):
        lines.append(f"- `{k}`: {_ts(v)}")
    sample = [parse_record(m) for m in c.markets(status="open", mve_filter="exclude", limit=5, max_pages=1)]
    lines += ["", f"Sample of {len(sample)} open markets:", "",
              "| ticker | yes bid | yes ask | ask size | 24h vol | close |", "| --- | --- | --- | --- | --- | --- |"]
    for m in sample:
        lines.append(f"| {m.get('ticker')} | {m.get('yes_bid_dollars')} | {m.get('yes_ask_dollars')} | "
                     f"{m.get('yes_ask_size_fp')} | {m.get('volume_24h_fp')} | {m.get('close_time')} |")
    if sample:
        t = sample[0]["ticker"]
        book = c.orderbook(t)
        lines += ["", f"Orderbook for `{t}` (best asks derived from bids): {best_asks(book)}"]
        raw = c.get("markets/orderbooks", {"tickers": ",".join(m["ticker"] for m in sample)})
        first = next(iter(raw.get("orderbooks") or []), None)
        lines.append(f"Batched orderbooks: response keys {sorted(raw)}, {len(raw.get('orderbooks') or [])} books "
                     f"for {len(sample)} tickers; first book keys {sorted(first) if isinstance(first, dict) else first}.")


def count_section(c: Client, lines: list[str]) -> None:
    t0 = time.monotonic()
    by_series: collections.Counter[str] = collections.Counter()
    n = high = 0
    for m in c.markets(status="open", mve_filter="exclude"):
        n += 1
        by_series[(m.get("event_ticker") or "").split("-")[0]] += 1
        if favorite_ask(parse_record(m)) is not None:
            high += 1
    secs = time.monotonic() - t0
    lines += ["", "## Open market count (combos excluded)", "",
              f"{n:,} open markets in {len(by_series):,} series; {high:,} with a side asking 97-99c with size behind it. "
              f"Took {secs:.0f}s and {c.calls} API calls in total.", "",
              "| series | open markets |", "| --- | --- |"]
    for s, k in by_series.most_common(20):
        lines.append(f"| {s} | {k:,} |")


def r2_section(lines: list[str]) -> bool:
    cfg = remote.config()
    s3 = remote.client(cfg)
    rel = f"state/smoke/{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.txt"
    body = b"kalshi_data smoke test\n"
    remote.put_bytes(s3, cfg, rel, body)
    ok = remote.get_bytes(s3, cfg, rel) == body
    remote.delete(s3, cfg, rel)
    lines += ["", "## R2", "", f"Round trip of `{rel}` in bucket `{cfg['R2_BUCKET']}`: {'ok' if ok else 'MISMATCH'}"]
    return ok


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--r2", action="store_true")
    ap.add_argument("--count", action="store_true")
    a = ap.parse_args(argv)
    lines = [f"# kalshi_data smoke test, {datetime.now(timezone.utc):%Y-%m-%d %H:%M UTC}", ""]
    c = Client()
    status = 0
    kalshi_section(c, lines)
    if a.count:
        count_section(c, lines)
    if a.r2:
        try:
            if not r2_section(lines):
                status = 1
        except remote.NotConfigured as e:
            lines += ["", "## R2", "", f"Skipped: {e}"]
            status = 1
    print("\n".join(lines))
    return status


if __name__ == "__main__":
    sys.exit(main())
