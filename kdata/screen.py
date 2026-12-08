"""Morning screen: one email a day listing the watchlist markets worth watching today.

    python update.py screen [--push] [--force] [--date YYYY-MM-DD]

Runs right after the daily snapshot (.github/workflows/daily.yml, ~5:47 am ET). It reads that day's
snapshots/markets and snapshots/orderbooks (from data/ if the snapshot just ran here, else from R2) and flags
markets that meet the [rules] in watchlist.toml: favorite side asking between ask_min and ask_max, at least
min_contracts at that ask, closing within max_hours_to_close. For each one it shows the liquidity on the
favorite side from the orderbook: contracts offered between ask_min and 0.99, their cost, and the profit if
the market settles your way after taker fees. For DOGE and WTI series it adds the underlying price, the
high/low so far, how many standard deviations the strike is away and a rough model chance that the favorite
side wins (kdata/underlying.py; run `update.py underlying` first). For YouTube view markets it adds the
artist's average daily views and SD from Kalshi's own settled values, recent weekly highs and the official
channel's daily views from the YouTube API as a proxy (kdata/youtube.py; `update.py youtube`). Every morning it adds the discovery scan's markets (outside the
watchlist) that meet the same rules.

The email goes out every morning, also when nothing qualifies, so a missing email means the run broke.
Delivery: email via the SMTP_* secrets and/or a phone push via ntfy.sh (NTFY_TOPIC secret). With --push it
records state/screen/sent-YYYY-MM-DD.json in R2 and won't send twice for a day (unless --force).
"""
from __future__ import annotations

import argparse
import io
import logging
import os
import re
import sys
from datetime import datetime, timezone

import pandas as pd
import requests

from . import alert, carbonarc, portwatch, remote, report, store, underlying, watchlist, youtube
from .fees import taker_fee
from .markets import MAX_TRADABLE
from .snapshot import NY, today_ny, upload

log = logging.getLogger("screen")

DISCOVERY_TOP = 15   # discovery markets shown in the email, by payoff at the ask
DEFAULT_RULES = {"ask_min": 0.97, "ask_max": 0.99, "min_contracts": 10, "max_hours_to_close": 48, "min_profit": 10,
                 # credit card spend section (Carbon Arc model): any close date, cheaper favorites allowed
                 "cc_ask_min": 0.80, "cc_min_model": 0.95,
                 # card spend rows need this many days of the month in: before that it is nearly all forecast
                 "cc_min_days": 10}
CC_TOP = 15


def labels() -> dict[str, str]:
    """[labels] in watchlist.toml: series ticker -> short name for the email."""
    import tomllib

    with open(watchlist.PATH, "rb") as f:
        return {str(k).upper(): str(v) for k, v in tomllib.load(f).get("labels", {}).items()}


def rules() -> dict:
    import tomllib

    with open(watchlist.PATH, "rb") as f:
        return {**DEFAULT_RULES, **tomllib.load(f).get("rules", {})}


def load(rel: str, use_r2: bool) -> pd.DataFrame | None:
    """A parquet file from data/ if present, else from R2 (when use_r2)."""
    local = store.read_parquet(store.DATA / rel)
    if local is not None or not use_r2:
        return local
    try:
        cfg = remote.config()
        return pd.read_parquet(io.BytesIO(remote.get_bytes(remote.client(cfg), cfg, rel)))
    except Exception as e:
        log.info("no %s in R2 (%s)", rel, e)
        return None


def hits(markets: pd.DataFrame, r: dict, now: datetime) -> pd.DataFrame:
    if markets is None or markets.empty:
        return pd.DataFrame()
    df = markets.copy()
    close = pd.to_datetime(df["close_time"], utc=True, errors="coerce")
    df["hours_to_close"] = (close - pd.Timestamp(now)).dt.total_seconds() / 3600
    m = (df["fav_ask"].fillna(0).between(r["ask_min"], r["ask_max"])
         & (df["fav_ask_size"].fillna(0) >= r["min_contracts"])
         & (df["hours_to_close"] > 0) & (df["hours_to_close"] <= r["max_hours_to_close"]))
    return df[m].sort_values("hours_to_close").reset_index(drop=True)


def depth(h: pd.DataFrame, books: pd.DataFrame | None, ask_min: float) -> pd.DataFrame:
    """Add depth_contracts / depth_cost / depth_profit: favorite-side asks from ask_min up to 0.99.

    Kalshi books hold bids only, so the asks on the favorite side are the bids on the other side at 1 - price.
    Without a book (e.g. discovery markets) depth is just the size at the best ask.
    """
    h = h.copy()
    if h.empty:
        return h.assign(depth_contracts=[], depth_cost=[], depth_profit=[])
    out = []
    for x in h.itertuples():
        lv = []
        if books is not None and len(books):
            other = "no" if x.fav_side == "yes" else "yes"
            b = books[(books["ticker"] == x.ticker) & (books["side"] == other)]
            lv = [(round(1 - p, 4), n) for p, n in zip(b["price"], b["contracts"])]
            lv = [(a, n) for a, n in lv if ask_min - 1e-9 <= a <= MAX_TRADABLE + 1e-9]
        if not lv:
            lv = [(x.fav_ask, x.fav_ask_size)]
        n = sum(c for _, c in lv)
        cost = sum(a * c for a, c in lv) + sum(taker_fee(a, c) for a, c in lv)
        out.append((n, cost, n - cost))
    h["depth_contracts"], h["depth_cost"], h["depth_profit"] = zip(*out)
    return h


def _s(v) -> str:
    return v if isinstance(v, str) else ""


def table(h: pd.DataFrame) -> list[str]:
    lines = []
    for x in h.itertuples():
        hrs = x.hours_to_close
        when = f"{hrs * 60:.0f} min" if hrs < 2 else (f"{hrs:.1f} h" if hrs < 48 else f"{hrs / 24:.1f} days")
        close_et = pd.Timestamp(x.close_time).tz_convert(NY).strftime("%a %H:%M ET")
        title, sub = _s(getattr(x, "title", "")), _s(getattr(x, "yes_sub_title", ""))
        lines.append(f"{x.ticker}  ({_s(getattr(x, 'group', '')) or _s(getattr(x, 'series_ticker', ''))})")
        if title or sub:
            lines.append(f"  {title}{' / ' + sub if sub else ''}")
        lines.append(f"  buy {str(x.fav_side).upper()} at {x.fav_ask:.2f}: {x.fav_ask_size:,.0f} contracts at that ask, "
                     f"{x.depth_contracts:,.0f} up to 0.99 (cost ${x.depth_cost:,.0f}, "
                     f"pays ${x.depth_profit:,.0f} after fees if right)")
        lines.append(f"  closes {close_et}, in {when}")
        u = underlying.describe(x) or _s(getattr(x, "yt_line", None)) or _s(getattr(x, "cc_line", None))
        if u:
            lines.append(f"  {u}")
        lines.append("")
    return lines


def screen(dt: str, now: datetime, use_r2: bool, overrides: dict | None = None) -> tuple[str, str, str, int]:
    """(subject, plain-text body, HTML body, number of watchlist hits)."""
    r = {**rules(), **(overrides or {})}
    markets = load(store.partition("snapshots/markets", dt), use_r2)
    if markets is None:
        raise SystemExit(f"No snapshot for {dt}; run `update.py snapshot` first.")
    books = load(store.partition("snapshots/orderbooks", dt), use_r2)
    bars = load(store.partition("underlying/bars", dt), use_r2)
    h = depth(hits(markets, r, now), books, r["ask_min"])
    h = h[h["depth_profit"] >= r["min_profit"]] if len(h) else h
    h = underlying.annotate(h, bars, now)
    h = youtube.annotate(h, load(store.partition("underlying/youtube", dt, name="history.parquet"), use_r2),
                         load(youtube.VIEWS_STATE, use_r2), now)
    ca_p = load(store.partition("underlying/carbonarc", dt, name="prisms.parquet"), use_r2)
    ca_a = load(store.partition("underlying/carbonarc", dt, name="arrays.parquet"), use_r2)
    ca_f = load(store.partition("underlying/carbonarc", dt, name="first_prints.parquet"), use_r2)
    h = carbonarc.annotate(h, ca_p, ca_a, ca_f)
    pw = load(store.partition("underlying/portwatch", dt, name="daily.parquet"), use_r2)
    h = portwatch.annotate(h, pw)
    cc = card_spend(markets, books, ca_p, ca_a, r, now, ca_f)
    disc = load(store.partition("discovery", dt), use_r2)
    dh = depth(hits(disc, r, now), None, r["ask_min"]) if disc is not None else pd.DataFrame()
    if len(dh):   # crypto (Coinbase) and chokepoint (PortWatch) markets outside the watchlist get a model too
        dh = portwatch.annotate(underlying.annotate(dh, bars, now), pw)

    head = (f"Favorite side asking {r['ask_min']:.2f}-{r['ask_max']:.2f} with ${r['min_profit']:g}+ profit up to 0.99, "
            f"closing within {r['max_hours_to_close']} h (card spend: any close date, model {r['cc_min_model']:.0%}+, "
            f"{r.get('cc_min_days', 0)}+ days of the month in). "
            f"{len(markets):,} open watchlist markets. Prices as of {as_of(markets, now)}.")
    titles = series_titles(use_r2)
    events = load(store.partition("ref/events", dt), use_r2)
    subs = dict(zip(events["event_ticker"], events["sub_title"])) \
        if events is not None and {"event_ticker", "sub_title"} <= set(events.columns) else {}
    kw = dict(labels=labels(), event_subs=subs, year=str(now.astimezone(NY).year))
    sections = []
    if len(h):
        for g, gdf in h.groupby(h["group"].fillna("Other") if "group" in h else pd.Series("Watchlist", h.index)):
            sections.append((str(g), report.rows(gdf.sort_values("depth_profit", ascending=False), titles, note,
                                                 **kw)))
    else:
        sections.append(("Watchlist", []))
    if len(cc):
        sections.append(("Credit card spend (Carbon Arc model, any close date)",
                         report.rows(cc.sort_values("depth_profit", ascending=False), titles, note, **kw)))
    if len(dh):
        has = dh["p_fav"].notna() if "p_fav" in dh else pd.Series(False, index=dh.index)
        for label, part in (("modeled (crypto, chokepoints)", dh[has]), ("no model yet", dh[~has])):
            if len(part):
                top = part.sort_values("depth_profit", ascending=False).head(DISCOVERY_TOP)
                sections.append((f"Outside the watchlist, {label}: top {len(top)} of {len(part)} by profit",
                                 report.rows(top, titles, note, **kw)))
    notes = report.load_notes()
    if len(h):
        subject = f"Kalshi screen {dt}: {len(h)} watchlist market(s) at {r['ask_min']:.2f}+ with liquidity"
    else:
        subject = f"Kalshi screen {dt}: nothing on the watchlist today"
    if len(cc):
        subject += f", {len(cc)} card spend"
    if len(dh):
        subject += f" (+{len(dh)} outside)"
    return subject, report.text(head, sections, notes), report.html(head, sections, notes), len(h)


def as_of(markets: pd.DataFrame, now: datetime) -> str:
    """When the snapshot's prices were read (its snapshot_ts), in New York time."""
    ts = pd.to_datetime(markets["snapshot_ts"], utc=True, errors="coerce").max() \
        if "snapshot_ts" in markets else pd.NaT
    t = (pd.Timestamp(now) if pd.isna(ts) else ts).tz_convert(NY)
    return f"{t:%a %b %-d, %-I:%M %p} ET"


def note(x) -> str:
    """The underlying context for a row, without the model %, which has its own column."""
    u = underlying.describe(x) or _s(getattr(x, "yt_line", None)) or _s(getattr(x, "cc_line", None)) \
        or _s(getattr(x, "pw_line", None))
    return re.sub(r";? ?model: .*$", "", u)


def series_titles(use_r2: bool) -> dict[str, str]:
    s = load("ref/series.parquet", use_r2)
    return dict(zip(s["ticker"], s["title"])) if s is not None and "title" in s else {}


def card_spend(markets, books, prisms, arrays, r: dict, now: datetime, first=None) -> pd.DataFrame:
    """Card spend markets with a Carbon Arc projection that makes the favorite likely, any close date.

    `first` holds the values Kalshi settled past months on (carbonarc.first_prints), for the revision haircut."""
    if prisms is None or markets is None or markets.empty or "rules_primary" not in markets:
        return pd.DataFrame()
    m = markets[markets["rules_primary"].fillna("").map(lambda s: "Carbon Arc" in s)].copy()
    if m.empty:
        return m
    close = pd.to_datetime(m["close_time"], utc=True, errors="coerce")
    m["hours_to_close"] = (close - pd.Timestamp(now)).dt.total_seconds() / 3600
    m = m[m["fav_ask"].fillna(0).between(r["cc_ask_min"], r["ask_max"]) & (m["fav_ask_size"].fillna(0) > 0)
          & (m["hours_to_close"] > 0)]
    if m.empty:
        return m
    m = m[[carbonarc.market_rules(x) is not None for _, x in m.iterrows()]]
    if m.empty:
        return m
    m = carbonarc.annotate(depth(m, books, r["cc_ask_min"]), prisms, arrays, first)
    m = m[m["p_fav"].notna() & (m["cc_days"].fillna(0).astype(float) >= r.get("cc_min_days", 0))]
    m = m[(m["p_fav"].astype(float) >= r["cc_min_model"]) & (m["depth_profit"] >= r["min_profit"])]
    if m.empty:
        return m
    m["edge"] = m["p_fav"].astype(float) - m["fav_ask"]
    return m.sort_values("edge", ascending=False).head(CC_TOP)


def push_ntfy(title: str, body: str, post=requests.post) -> bool:
    topic = (os.environ.get("NTFY_TOPIC") or "").strip()
    if not topic:
        return False
    server = (os.environ.get("NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
    post(f"{server}/{topic}", data=body[:3500].encode(), headers={"Title": title, "Tags": "chart"}, timeout=20)
    return True


def already_sent(dt: str) -> bool:
    cfg = remote.config()
    return bool(remote.list_objects(remote.client(cfg), cfg, f"state/screen/sent-{dt}.json"))


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py screen")
    ap.add_argument("--push", action="store_true", help="read missing files from R2, send, and record the send in R2")
    ap.add_argument("--force", action="store_true", help="send even if today's screen already went out")
    ap.add_argument("--date", help="snapshot date (New York), default today")
    ap.add_argument("--dry-run", action="store_true", help="print only, don't send")
    ap.add_argument("--rule", action="append", default=[], metavar="KEY=VALUE",
                    help="override a [rules] value for this run, e.g. --rule cc_min_days=0 with --dry-run")
    a = ap.parse_args(argv)
    overrides = {k: float(v) for k, v in (x.split("=", 1) for x in a.rule)}
    now = datetime.now(timezone.utc)
    dt = a.date or today_ny(now)
    if a.push and not a.force and not a.dry_run and already_sent(dt):
        print(f"Screen for {dt} already sent; nothing to do (use --force to resend).")
        return 0
    subject, body, body_html, _ = screen(dt, now, a.push, overrides)
    print(f"# {subject}\n\n```\n{body}```")
    if a.dry_run:
        return 0
    sent = {"email": False, "ntfy": False}
    try:
        sent["ntfy"] = push_ntfy(subject, body)
    except requests.RequestException as e:
        log.warning("ntfy push failed: %s", e)
    sent["email"] = alert.send(alert.compose(subject, body, body_html))
    if a.push and any(sent.values()):
        rel = f"state/screen/sent-{dt}.json"
        store.write_json({"dt": dt, "sent_at": datetime.now(timezone.utc), "subject": subject, **sent},
                         store.DATA / rel)
        upload([rel])
    return 0


if __name__ == "__main__":
    sys.exit(main())
