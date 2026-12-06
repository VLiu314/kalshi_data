"""Turn API market and orderbook objects into flat rows."""
from __future__ import annotations

import pandas as pd

from .client import book_levels, parse_record

# An ask of 1.00 only means nobody bids the other side; it is not a tradable price.
MAX_TRADABLE = 0.99


def favorite(m: dict) -> tuple[str | None, float | None, float]:
    """(side, ask, size at ask) for the side with the higher tradable ask, or (None, None, 0).

    Size at the NO ask is the size of the best YES bid (the same resting orders), and vice versa.
    """
    best = (None, None, 0.0)
    for side, ask, size in (("yes", m.get("yes_ask_dollars"), m.get("yes_ask_size_fp")),
                            ("no", m.get("no_ask_dollars"), m.get("yes_bid_size_fp"))):
        if ask is None or ask > MAX_TRADABLE or not size:
            continue
        if best[1] is None or ask > best[1]:
            best = (side, ask, float(size))
    return best


def favorite_ask(m: dict, lo: float = 0.97) -> float | None:
    side, ask, _ = favorite(m)
    return ask if ask is not None and ask >= lo else None


def market_rows(raw: list[dict], **extra) -> pd.DataFrame:
    rows = []
    for m in raw:
        r = parse_record(m)
        side, ask, size = favorite(r)
        r.update(fav_side=side, fav_ask=ask, fav_ask_size=size, **extra)
        rows.append(r)
    return pd.DataFrame(rows)


def book_rows(books: list[dict], **extra) -> pd.DataFrame:
    """One row per price level: ticker, side (of the bid), price, contracts, rank (0 = best)."""
    rows = []
    for b in books:
        for side, levels in book_levels(b).items():
            for rank, (price, n) in enumerate(levels):
                rows.append({"ticker": b.get("ticker"), "side": side, "price": price, "contracts": n, "rank": rank,
                             **extra})
    return pd.DataFrame(rows, columns=["ticker", "side", "price", "contracts", "rank", *extra])
