"""Near-close watcher: hourly checks of watchlist markets closing soon, every-minute polls in their last hour.

    python update.py watch [--push] [--minutes 60] [--interval 60]

Each run (hourly, from .github/workflows/watch.yml):
  1. Pulls the open markets in every watchlist series and keeps those closing within `window_hours` (48).
  2. If any of them close within the next `loop_minutes` x 2 (120 min), it stays up for `loop_minutes` (60)
     and polls just those markets and their orderbooks every `interval` seconds. Two consecutive hourly runs
     therefore cover each market's whole last hour.
  3. Alerts once per market per day when it meets the [rules] in watchlist.toml: favorite side asking
     between ask_min and ask_max, at least min_contracts at that ask, closing within max_hours_to_close.

Writes intraday/dt=YYYY-MM-DD/run-HHMMSS.parquet (one row per market per poll: prices, sizes, favorite
side/ask/size, minutes to close, poll_ts) and keeps sent alerts in state/watch/alerted-YYYY-MM-DD.json.
Alerts go by email (SMTP_* secrets) and/or phone push through ntfy.sh (NTFY_TOPIC secret), whichever is set.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

from . import alert, remote, store, watchlist
from .client import Client
from .markets import market_rows
from .snapshot import NY, all_series, today_ny, upload

log = logging.getLogger("watch")

DEFAULT_RULES = {"ask_min": 0.97, "ask_max": 0.99, "min_contracts": 10, "max_hours_to_close": 48}
WINDOW_HOURS = 48


def rules() -> dict:
    import tomllib

    with open(watchlist.PATH, "rb") as f:
        return {**DEFAULT_RULES, **tomllib.load(f).get("rules", {})}


def closing_soon(c: Client, wl: dict[str, str], now: datetime, hours: float = WINDOW_HOURS) -> pd.DataFrame:
    """Open watchlist markets closing within `hours`, with favorite side/ask/size and minutes_to_close."""
    frames = []
    for t, group in sorted(wl.items()):
        # close-time filters can't be combined with status=open, so bound the close time on both sides instead
        rows = list(c.markets(series_ticker=t, min_close_ts=int(now.timestamp()),
                              max_close_ts=int((now + timedelta(hours=hours)).timestamp())))
        if rows:
            frames.append(market_rows(rows, group=group, series_ticker=t))
    if not frames:
        return pd.DataFrame(columns=["ticker", "close_time", "minutes_to_close", "fav_ask", "fav_ask_size"])
    df = pd.concat(frames, ignore_index=True)
    return add_minutes(df, now)


def add_minutes(df: pd.DataFrame, now: datetime) -> pd.DataFrame:
    close = pd.to_datetime(df["close_time"], utc=True, errors="coerce")
    df["minutes_to_close"] = (close - pd.Timestamp(now)).dt.total_seconds() / 60
    return df[df["minutes_to_close"] > 0].reset_index(drop=True)


def poll(c: Client, tickers: list[str], meta: pd.DataFrame, now: datetime) -> pd.DataFrame:
    rows = []
    for i in range(0, len(tickers), 100):
        rows += list(c.markets(tickers=",".join(tickers[i:i + 100]), max_pages=1))
    if not rows:
        return pd.DataFrame()
    df = market_rows(rows)
    keep = [k for k in ("group", "series_ticker") if k in meta]
    df = df.merge(meta[["ticker", *keep]], on="ticker", how="left")
    return add_minutes(df, now)


def hits(df: pd.DataFrame, r: dict) -> pd.DataFrame:
    if df.empty:
        return df
    m = (df["fav_ask"].fillna(0).between(r["ask_min"], r["ask_max"])
         & (df["fav_ask_size"].fillna(0) >= r["min_contracts"])
         & (df["minutes_to_close"] <= r["max_hours_to_close"] * 60))
    return df[m]


def alert_text(h: pd.DataFrame) -> str:
    lines = []
    for x in h.sort_values("minutes_to_close").itertuples():
        mins = x.minutes_to_close
        when = f"{mins:.0f} min" if mins < 120 else f"{mins / 60:.1f} h"
        lines.append(f"{x.ticker}: buy {str(x.fav_side).upper()} at {x.fav_ask:.2f}, "
                     f"{x.fav_ask_size:,.0f} contracts at that ask, closes in {when}")
    return "\n".join(lines)


def push_ntfy(title: str, body: str, post=requests.post) -> bool:
    topic = (os.environ.get("NTFY_TOPIC") or "").strip()
    if not topic:
        return False
    server = (os.environ.get("NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
    post(f"{server}/{topic}", data=body.encode(), headers={"Title": title, "Priority": "high", "Tags": "chart"},
         timeout=20)
    return True


def send_alerts(h: pd.DataFrame, sent: set[str]) -> list[str]:
    new = h[~h["ticker"].isin(sent)].drop_duplicates("ticker")
    if new.empty:
        return []
    title = f"Kalshi: {len(new)} market(s) at {new['fav_ask'].min():.2f}+ near close"
    body = alert_text(new)
    log.info("alert:\n%s", body)
    try:
        push_ntfy(title, body)
    except requests.RequestException as e:
        log.warning("ntfy push failed: %s", e)
    try:
        alert.send(alert.compose(title, body))
    except Exception as e:  # an email problem must not stop the polling
        log.warning("email alert failed: %s", e)
    return new["ticker"].tolist()


def load_sent(dt: str, use_r2: bool) -> set[str]:
    rel = f"state/watch/alerted-{dt}.json"
    if use_r2:
        try:
            cfg = remote.config()
            return set(json.loads(remote.get_bytes(remote.client(cfg), cfg, rel)))
        except Exception:
            return set()
    return set(store.read_json(store.DATA / rel, []))


def run(c: Client, minutes: float, interval: float, push: bool, clock=lambda: datetime.now(timezone.utc),
        sleep=time.sleep) -> tuple[pd.DataFrame, list[str], list[str]]:
    start = clock()
    dt = today_ny(start)
    r = rules()
    wl = watchlist.resolve(watchlist.load(), all_series(c))
    soon = closing_soon(c, wl, start)
    polls = [soon.assign(poll_ts=start.isoformat(), kind="hourly")]
    sent = load_sent(dt, push)
    alerted = send_alerts(hits(soon, r), sent)
    sent |= set(alerted)

    near = soon[soon["minutes_to_close"] <= 2 * minutes]
    lines = [f"# Near-close watch {start.astimezone(NY):%Y-%m-%d %H:%M} ET", "",
             f"{len(soon)} watchlist markets close within {WINDOW_HOURS} h; {len(hits(soon, r))} meet the rules "
             f"(ask {r['ask_min']:.2f}-{r['ask_max']:.2f}, >= {r['min_contracts']} contracts).", ""]
    if not near.empty:
        tickers = near["ticker"].tolist()
        end = start + timedelta(minutes=minutes)
        last_close = start + timedelta(minutes=float(near["minutes_to_close"].max()))
        end = min(end, last_close + timedelta(minutes=1))
        lines.append(f"Polling {len(tickers)} markets every {interval:.0f}s until {end.astimezone(NY):%H:%M} ET.")
        n = 0
        while True:
            sleep(interval)
            now = clock()
            if now >= end:
                break
            p = poll(c, tickers, near, now)
            if p.empty:
                break
            polls.append(p.assign(poll_ts=now.isoformat(), kind="minute"))
            n += 1
            new = send_alerts(hits(p, r), sent)
            alerted += new
            sent |= set(new)
            tickers = p["ticker"].tolist()
        lines.append(f"{n} polls.")
    df = pd.concat([p for p in polls if len(p)], ignore_index=True) if any(len(p) for p in polls) else pd.DataFrame()
    written = []
    if len(df):
        rel = store.partition("intraday", dt, name=f"run-{start:%H%M%S}.parquet")
        store.write_parquet(df, store.DATA / rel)
        written.append(rel)
    if alerted:
        rel = f"state/watch/alerted-{dt}.json"
        store.write_json(sorted(sent), store.DATA / rel)
        written.append(rel)
    if alerted:
        lines += ["", "Alerts sent:", "", "```", alert_text(df[df["ticker"].isin(alerted)].drop_duplicates("ticker", keep="first")), "```"]
    hs = hits(soon, r)
    hs = hs[~hs["ticker"].isin(alerted)] if len(hs) else hs
    if len(hs):
        lines += ["", "Also meeting the rules (already alerted earlier today):", "", "```", alert_text(hs), "```"]
    if push and written:
        upload(written)
    return df, written, lines


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py watch")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--minutes", type=float, default=60, help="how long to keep polling markets near close")
    ap.add_argument("--interval", type=float, default=60, help="seconds between polls")
    a = ap.parse_args(argv)
    c = Client()
    _, _, lines = run(c, a.minutes, a.interval, a.push)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
