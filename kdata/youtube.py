"""YouTube views for the KXYTVIEWS* markets: exact past values from Kalshi plus a live proxy from the YouTube API.

    python update.py youtube [--push]

Kalshi settles these markets on each artist's global daily views on YouTube Charts. No official API exposes
that number, so this module combines two sources:

1. Exact history, from Kalshi itself: every settled KXYTVIEWSD market carries the artist's daily views for that
   day as expiration_value, and every settled KXYTVIEWSW market carries the week's highest daily views. Written
   to underlying/youtube/dt=YYYY-MM-DD/history.parquet (code, artist, kind = day|week, date, views).
2. A proxy for the current trend, from the YouTube Data API v3 (needs the YOUTUBE_API_KEY secret): each
   artist's official channel's total view count, once a day (channels.list, 1 quota unit per 50 channels).
   The day-to-day change is the channel's daily views: NOT the number Kalshi settles on (YouTube Charts also
   counts other uploads of the artist's music), but it moves with it. Channel ids are found once by search
   (100 units each, cached in state/youtube/channels.json); fix a wrong match under [youtube.channels] in
   watchlist.toml. Totals accumulate in state/youtube/channel_views.parquet.

`annotate(markets, history, channel_views, now)` adds yt_line (one line for the screen) and p_fav: a normal model
of daily views from the exact history (mean and SD of the last 60 daily values; for "at any point during"
markets, the chance that at least one of the days left beats the strike).
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import sys
from datetime import datetime, timezone

import pandas as pd

from . import http, remote, store, tails, watchlist
from .client import Client
from .snapshot import NY, today_ny, upload

log = logging.getLogger("youtube")

SERIES = {"KXYTVIEWSD": "day", "KXYTVIEWSW": "week", "KXYTVIEWSHIGH": "month"}
API = "https://www.googleapis.com/youtube/v3"
CHANNELS_STATE = "state/youtube/channels.json"
VIEWS_STATE = "state/youtube/channel_views.parquet"
HISTORY_DAYS = 60
_MON = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV",
                                     "DEC"], 1)}


# ---- parsing Kalshi tickers and titles ----

def parse_event(event_ticker: str) -> tuple[str, str, pd.Timestamp | None] | None:
    """KXYTVIEWSD-TAY26DEC01 -> ('KXYTVIEWSD', 'TAY', 2026-12-01). Monthly tickers (ARI27JAN) give no day."""
    m = re.match(r"^(KXYTVIEWS(?:D|W|HIGH))-([A-Z]+?)(\d{2})([A-Z]{3})(\d{2})?$", event_ticker or "")
    if not m:
        return None
    series, code, yy, mon, dd = m.groups()
    if mon not in _MON:
        return None
    date = pd.Timestamp(2000 + int(yy), _MON[mon], int(dd)) if dd else None
    return series, code, date


def artist_name(title: str) -> str | None:
    m = re.search(r"Will (.+?) have above", title or "")
    return m.group(1).strip() if m else None


def views_value(v) -> float | None:
    """expiration_value like '14,224,601' -> 14224601.0; 'Yes'/'' -> None."""
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


# ---- exact history from Kalshi ----

def kalshi_history(c: Client) -> pd.DataFrame:
    rows = {}
    for series, kind in SERIES.items():
        if kind == "month":   # monthly markets settle as Yes/No, no value
            continue
        for src in (c.historical_markets, c.markets):
            params = {"series_ticker": series} | ({"status": "settled"} if src == c.markets else {})
            for m in src(**params):
                p = parse_event(m.get("event_ticker", ""))
                v = views_value(m.get("expiration_value"))
                if not p or v is None or p[2] is None:
                    continue
                rows[m["event_ticker"]] = {"code": p[1], "artist": artist_name(m.get("title", "")), "kind": kind,
                                           "date": p[2], "views": v}
    cols = ["code", "artist", "kind", "date", "views"]
    return pd.DataFrame(list(rows.values()), columns=cols).sort_values(["code", "kind", "date"]).reset_index(drop=True)


# ---- YouTube Data API proxy ----

def _api(path: str, params: dict, key: str, get=http.get) -> dict:
    # the key goes in a header, so it never shows up in a logged URL
    return get(f"{API}/{path}", params=params, headers={"X-Goog-Api-Key": key}).json()


def is_topic(title: str | None) -> bool:
    """YouTube's auto-generated "Artist - Topic" channels hold art tracks, not the artist's videos."""
    return (title or "").rstrip().endswith("- Topic")


def find_channel(name: str, key: str, get=http.get) -> dict | None:
    """The artist's own channel: the first search hit that isn't an auto-generated "- Topic" channel."""
    body = _api("search", {"part": "snippet", "type": "channel", "q": name, "maxResults": 5}, key, get)
    items = body.get("items") or []
    pick = next((it for it in items if not is_topic(it["snippet"].get("title"))), items[0] if items else None)
    if not pick:
        return None
    s = pick["snippet"]
    return {"channel_id": s.get("channelId") or pick["id"]["channelId"], "channel_title": s.get("title")}


def channel_views(ids: list[str], key: str, get=http.get) -> dict[str, float]:
    out = {}
    for i in range(0, len(ids), 50):
        body = _api("channels", {"part": "statistics", "id": ",".join(ids[i:i + 50]), "maxResults": 50}, key, get)
        for it in body.get("items") or []:
            out[it["id"]] = float(it["statistics"]["viewCount"])
    return out


def overrides() -> dict[str, str]:
    import tomllib

    with open(watchlist.PATH, "rb") as f:
        return dict(tomllib.load(f).get("youtube", {}).get("channels", {}))


def artists_from(markets: pd.DataFrame | None) -> dict[str, str]:
    """code -> artist name for the open YouTube markets."""
    out = {}
    if markets is None or markets.empty:
        return out
    for et, title in zip(markets["event_ticker"], markets["title"]):
        p = parse_event(et)
        if p and p[1] not in out and artist_name(title):
            out[p[1]] = artist_name(title)
    return out


def _r2_json(rel: str, use_r2: bool, default):
    local = store.read_json(store.DATA / rel)
    if local is not None or not use_r2:
        return local if local is not None else default
    try:
        cfg = remote.config()
        return json.loads(remote.get_bytes(remote.client(cfg), cfg, rel))
    except Exception:
        return default


def update_channels(artists: dict[str, str], key: str, use_r2: bool, get=http.get) -> tuple[dict, list[str]]:
    """code -> {artist, channel_id, channel_title, source}. Searches only for artists not seen before."""
    known = _r2_json(CHANNELS_STATE, use_r2, {})
    fixed = overrides()
    notes = []
    for code, name in sorted(artists.items()):
        if name in fixed:
            if known.get(code, {}).get("channel_id") != fixed[name]:
                known[code] = {"artist": name, "channel_id": fixed[name], "channel_title": None, "source": "override"}
            continue
        if code in known and not (known[code].get("source") == "search" and is_topic(known[code].get("channel_title"))):
            continue
        try:
            ch = find_channel(name, key, get)
        except Exception as e:
            notes.append(f"channel search for {name} failed: {e}")
            continue
        if ch:
            known[code] = {"artist": name, **ch, "source": "search"}
            notes.append(f"{name}: matched channel '{ch['channel_title']}' ({ch['channel_id']}); "
                         f"fix under [youtube.channels] in watchlist.toml if wrong")
    return known, notes


# ---- model ----

def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def up_tail(z: float, floor: bool = True) -> float:
    """P(daily views > strike) for a strike z SD from the mean: the normal tail, floored at the share of past
    settles that went that far (kdata/tails.py; views spike up far more often than a normal curve says).
    floor=False gives the normal curve alone."""
    if not floor:
        return 1 - _phi(z)
    if z >= 0:
        return max(1 - _phi(z), tails.observed(z, tails.VIEWS_UP))
    return 1 - max(_phi(z), tails.observed(-z, tails.VIEWS_DOWN))


def _m(v: float) -> str:
    return f"{v / 1e6:,.1f}M"


def period_days_left(kind: str, close: pd.Timestamp, now: pd.Timestamp, date: pd.Timestamp | None) -> int:
    """Days whose views are still unknown. Daily views for day D are final the next day (ET)."""
    today = now.tz_convert(NY).normalize().tz_localize(None)
    if kind == "day":
        return 1 if date is None or date >= today - pd.Timedelta(days=1) else 0
    end = date if date is not None else close.tz_convert(NY).normalize().tz_localize(None) - pd.Timedelta(days=1)
    return max(int((end - today).days) + 2, 0)   # yesterday is usually not settled yet at 6 am


def annotate(markets: pd.DataFrame, history: pd.DataFrame | None, cviews: pd.DataFrame | None,
             now: datetime) -> pd.DataFrame:
    df = markets.copy()
    if "yt_line" not in df:
        df["yt_line"] = None
    if "p_fav" not in df:
        df["p_fav"] = None
    for c in ("basis", "p_curve"):
        if c not in df:
            df[c] = None
    if df.empty:
        return df
    now_ts = pd.Timestamp(now)
    for i, m in df.iterrows():
        p = parse_event(str(m.get("event_ticker", "")))
        if not p:
            continue
        series, code, date = p
        kind = SERIES[series]
        name = artist_name(str(m.get("title", ""))) or code
        k = m.get("floor_strike")
        if k is None or pd.isna(k):
            continue
        parts = []
        py = py_curve = None
        basis = ""
        if history is not None and len(history):
            h = history[(history["code"] == code)]
            d = h[h["kind"] == "day"].sort_values("date").tail(HISTORY_DAYS)["views"]
            w = h[h["kind"] == "week"].sort_values("date").tail(4)["views"]
            if len(d) >= 5:
                mu, sd = float(d.mean()), float(d.std())
                z = (k - mu) / sd if sd > 0 else float("inf")
                basis = f"avg {_m(mu)}/day, strike {abs(z):.1f} SD {'above' if z > 0 else 'below'}"
                parts.append(f"{name}: avg {_m(mu)} daily views (SD {_m(sd)}, {len(d)} days of Kalshi settles); "
                             f"strike {_m(k)} is {abs(z):.1f} SD {'above' if z > 0 else 'below'}")
                n = period_days_left(kind, pd.Timestamp(m["close_time"]), now_ts, date)
                dd = h[h["kind"] == "day"]
                if kind == "week" and date is not None and \
                        (dd[(dd["date"] > date - pd.Timedelta(days=7)) & (dd["date"] <= date)]["views"] > k).any():
                    py = py_curve = 1.0   # a day this week already beat the strike
                elif n > 0 and sd > 0:
                    py = 1 - (1 - up_tail(z)) ** n if kind != "day" else up_tail(z)
                    py_curve = 1 - (1 - up_tail(z, False)) ** n if kind != "day" else up_tail(z, False)
            wk = h[h["kind"] == "week"].sort_values("date").tail(12)["views"]
            if len(d) < 5 and kind == "week" and len(wk) >= 4:
                # no daily settles for this artist: model the week's high from past weekly highs
                mu, sd = float(wk.mean()), float(wk.std())
                z = (k - mu) / sd if sd > 0 else float("inf")
                basis = f"weekly highs avg {_m(mu)}, strike {abs(z):.1f} SD {'above' if z > 0 else 'below'}"
                parts.append(f"{name}: weekly highs avg {_m(mu)} (SD {_m(sd)}, {len(wk)} weeks of Kalshi settles); "
                             f"strike {_m(k)} is {abs(z):.1f} SD {'above' if z > 0 else 'below'}")
                if sd > 0:
                    py = up_tail(z)
                    py_curve = up_tail(z, False)
            if len(w):
                parts.append("recent weekly highs " + ", ".join(_m(x) for x in w))
        if cviews is not None and len(cviews):
            cv = cviews[cviews["code"] == code].sort_values("ts")
            if len(cv) >= 2:
                delta = cv["view_count"].diff().dropna().tail(7)
                parts.append(f"official channel ~{_m(float(delta.iloc[-1]))}/day lately (7d avg "
                             f"{_m(float(delta.mean()))}; YouTube API proxy, not the settled number)")
        if not parts:
            continue
        line = "; ".join(parts)
        if py is not None:
            pf = py if m.get("fav_side") == "yes" else 1 - py
            df.at[i, "p_fav"] = pf
            if py_curve is not None:
                df.at[i, "p_curve"] = py_curve if m.get("fav_side") == "yes" else 1 - py_curve
            pct = ">99.9" if pf > 0.999 else f"{100 * pf:.1f}"
            line += f"; model: {str(m.get('fav_side')).upper()} wins {pct}%"
        df.at[i, "yt_line"] = line
        df.at[i, "basis"] = basis or None
    return df


# ---- daily job ----

def run(c: Client, dt: str, now: datetime, push: bool, get=http.get) -> tuple[list[str], list[str]]:
    from .screen import load   # late import: screen imports this module

    written, lines = [], [f"# YouTube views {dt}", ""]
    hist = kalshi_history(c)
    rel = store.partition("underlying/youtube", dt, name="history.parquet")
    store.write_parquet(hist, store.DATA / rel)
    written.append(rel)
    lines.append(f"Exact history from Kalshi: {len(hist)} values for {hist['code'].nunique()} artists "
                 f"({(hist['kind'] == 'day').sum()} daily, {(hist['kind'] == 'week').sum()} weekly highs).")

    key = (os.environ.get("YOUTUBE_API_KEY") or "").strip()
    if not key:
        lines.append("YOUTUBE_API_KEY not set: skipping the channel-views proxy.")
        return written, lines
    markets = load(store.partition("snapshots/markets", dt), push)
    yt = markets[markets["series_ticker"].isin(list(SERIES))] if markets is not None else None
    channels, notes = update_channels(artists_from(yt), key, push, get)
    store.write_json(channels, store.DATA / CHANNELS_STATE)
    written.append(CHANNELS_STATE)
    ids = {v["channel_id"]: code for code, v in channels.items()}
    counts = channel_views(list(ids), key, get) if ids else {}
    today = pd.DataFrame([{"code": ids[cid], "artist": channels[ids[cid]]["artist"], "channel_id": cid,
                           "view_count": n, "ts": now.isoformat(), "dt": dt} for cid, n in counts.items()])
    prev = load(VIEWS_STATE, push)
    allv = pd.concat([x for x in (prev, today) if x is not None and len(x)], ignore_index=True) \
        if (prev is not None and len(prev)) or len(today) else today
    if len(allv):
        allv = allv.drop_duplicates(["channel_id", "dt"], keep="last")
        store.write_parquet(allv, store.DATA / VIEWS_STATE)
        written.append(VIEWS_STATE)
    lines.append(f"Channel views (proxy): {len(counts)} channels, {allv['dt'].nunique() if len(allv) else 0} days "
                 f"of history.")
    lines += [f"- {n}" for n in notes]
    return written, lines


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py youtube")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--date", help="file under this date instead of today (testing)")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    dt = a.date or today_ny(now)
    written, lines = run(Client(), dt, now, a.push)
    if a.push:
        upload(written)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
