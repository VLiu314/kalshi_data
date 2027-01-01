"""Card spend paper run: log the Carbon Arc model's odds against Kalshi's card spend markets. Places no bets.

    python update.py cardpaper [--push] [--force]         # daily, after the carbonarc step
    python update.py cardpaper --score 2027-01            # after the month settles (~5th of the next month)
    python update.py cardpaper --replay 2026-12 [--push]  # rebuild a past month from saved data (not a clean test)
    python update.py cardpaper --score 2026-12 --replay   # score that rebuild

Each morning every open card spend market (every strike, both sides, not only the emailed favorites) is priced
with the same model the email uses (kdata/carbonarc.annotate: month so far + rest of month, restatement cut, history
floor) against that morning's snapshot prices. Writes paper/cardspend/dt=YYYY-MM-DD/part.parquet, one row per
market: the model's YES chance, the normal-curve chance, the projection and SD, days of data in, best bid/ask and
sizes, the paper pick if any, and whether the email listed the market that day.

The rules were set on Jan 1 2027, before any January result, and are not to be tuned on the results:
  - a market can be paper-bet once 10+ days of its month are in (the email's own bar, cc_min_days);
  - a paper bet is the first such day the model's edge on a side is at least MIN_EDGE after the taker fee, with
    the spread at most MAX_SPREAD; one contract at the ask, once per market;
  - PASS for a month = those bets average at least PASS_CENTS per contract after fees, AND they still do with each
    company/array weighted equally (a strike ladder on one company is one bet, not ten), AND the model's Brier
    score beats Kalshi's mid-price on the same rows;
  - merchants in the same month move together (same consumer, same restatement), so one month is one draw: the
    verdict on the method waits for three settled months (Jan, Feb, Mar 2027). Each month is reported on its own.
The email's own picks (model 95%+, favorite at 0.80-0.99, 10+ days in) are scored the same way, separately.

A --replay month is rebuilt from the daily copies saved in R2 with today's code. The model was changed during
December 2026 while looking at December data, so a December replay is informative but not a clean test; it is
written to paper/cardspend_replay/ and never mixed with the live log.
"""
from __future__ import annotations

import argparse
import calendar
import io
import logging
import sys
from datetime import date, datetime, timezone

import pandas as pd

from . import carbonarc, remote, store
from .client import Client
from .screen import load, rules as screen_rules
from .snapshot import today_ny, upload

log = logging.getLogger("cardpaper")

TABLE = "paper/cardspend"
REPLAY = "paper/cardspend_replay"
MIN_DAYS = 10               # days of the month in before a paper bet (the email's cc_min_days)
MIN_EDGE = 0.05             # dollars per contract, after the fee
MAX_SPREAD = 0.50
PASS_CENTS = 3.0
MONTHS_FOR_VERDICT = 3


def fee(p: float) -> float:
    """Taker fee per contract on a large order (no per-order rounding), as in the rain paper run."""
    return 0.07 * p * (1 - p)


def decide(p_yes: float, bid: float | None, ask: float | None) -> tuple[str, float, float] | None:
    """(side, price paid, edge) if a side clears MIN_EDGE after the fee, else None."""
    if bid is None or ask is None or ask - bid > MAX_SPREAD:
        return None
    yes, no = p_yes - ask - fee(ask), bid - p_yes - fee(bid)
    if yes >= MIN_EDGE and ask < 0.99:
        return "yes", ask, yes
    if no >= MIN_EDGE and bid > 0.01:
        return "no", round(1 - bid, 4), no
    return None


def next_month(month: str) -> str:
    y, m = int(month[:4]), int(month[5:])
    return f"{y + (m == 12)}-{m % 12 + 1:02d}"


def _f(v) -> float | None:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


def build(markets: pd.DataFrame, prisms: pd.DataFrame, arrays: pd.DataFrame | None, first: pd.DataFrame | None,
          day: str, now: datetime, r: dict | None = None) -> pd.DataFrame:
    """One row per open card spend market the model can price."""
    cols = ["date", "priced_at", "ticker", "series_ticker", "event_ticker", "month", "kind", "name", "strike",
            "days_known", "days", "proj", "sd", "cut", "p_yes", "p_yes_curve", "yes_bid", "yes_ask", "yes_ask_size",
            "no_ask_size", "eligible", "side", "price", "edge", "email_pick"]
    if markets is None or markets.empty or prisms is None or prisms.empty or "rules_primary" not in markets:
        return pd.DataFrame(columns=cols)
    r = r or screen_rules()
    m = markets[markets["rules_primary"].fillna("").str.contains("Carbon Arc")].copy()
    close = pd.to_datetime(m["close_time"], utc=True, errors="coerce")
    m = m[close > pd.Timestamp(now)]
    m = m[[carbonarc.market_rules(x) is not None for _, x in m.iterrows()]]
    if m.empty:
        return pd.DataFrame(columns=cols)
    a = carbonarc.annotate(m, prisms, arrays, first)
    rows = []
    for x in a[a["p_fav"].notna()].itertuples():
        rl = carbonarc.market_rules(x._asdict()) or {}
        fav = str(getattr(x, "fav_side", ""))
        p = float(x.p_fav) if fav == "yes" else 1 - float(x.p_fav)
        pc = float(x.p_curve) if fav == "yes" else 1 - float(x.p_curve)
        ask, no_ask = _f(getattr(x, "yes_ask_dollars", None)), _f(getattr(x, "no_ask_dollars", None))
        ask = ask if ask and 0 < ask < 1 else None
        bid = round(1 - no_ask, 4) if no_ask and 0 < no_ask < 1 else None
        days = calendar.monthrange(int(rl["month"][:4]), int(rl["month"][5:]))[1]
        known = int(x.cc_days or 0)
        eligible = known >= MIN_DAYS
        pick = decide(p, bid, ask) if eligible else None
        fav_ask = _f(getattr(x, "fav_ask", None)) or 0.0
        email = bool(eligible and r["cc_ask_min"] <= fav_ask <= r["ask_max"] and float(x.p_fav) >= r["cc_min_model"])
        rows.append({
            "date": day, "priced_at": now.isoformat(timespec="seconds"), "ticker": x.ticker,
            "series_ticker": getattr(x, "series_ticker", None) or str(x.ticker).split("-")[0],
            "event_ticker": getattr(x, "event_ticker", None), "month": rl["month"], "kind": rl["kind"],
            "name": rl.get("entity") or rl.get("array"), "strike": float(x.floor_strike), "days_known": known,
            "days": days, "proj": _f(x.cc_proj), "sd": _f(x.cc_sd), "cut": _f(x.cc_cut), "p_yes": p,
            "p_yes_curve": pc, "yes_bid": bid, "yes_ask": ask,
            "yes_ask_size": _f(getattr(x, "yes_ask_size_fp", None)), "no_ask_size": _f(getattr(x, "yes_bid_size_fp", None)),
            "eligible": eligible, "side": pick and pick[0], "price": pick and pick[1], "edge": pick and pick[2],
            "email_pick": email})
    return pd.DataFrame(rows, columns=cols)


# ---- reading saved days ----

def saved_days(table: str, month_prefix: str, use_r2: bool) -> pd.DataFrame:
    """Every saved paper row under table whose date starts with month_prefix (YYYY-MM or YYYY)."""
    frames = {}
    for p in sorted((store.DATA / table).glob(f"dt={month_prefix}*/part.parquet")):
        frames[p.parent.name] = pd.read_parquet(p)
    if use_r2:
        cfg = remote.config()
        s3 = remote.client(cfg)
        for rel in remote.list_objects(s3, cfg, f"{table}/dt={month_prefix}"):
            frames[rel.split("/")[-2]] = pd.read_parquet(io.BytesIO(remote.get_bytes(s3, cfg, rel)))
    return pd.concat([f for _, f in sorted(frames.items())], ignore_index=True) if frames else pd.DataFrame()


# ---- scoring ----

def first_bets(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["side"].notna()].sort_values("date").drop_duplicates("ticker")


def score(df: pd.DataFrame, results: dict[str, str]) -> dict:
    """The pre-set test on rows of one target month. `results`: ticker -> 'yes' | 'no'."""
    df = df[df["ticker"].isin(results) & df["eligible"].astype(bool)].copy()
    df["y"] = df["ticker"].map(results).eq("yes").astype(float)
    q = df.dropna(subset=["yes_bid", "yes_ask"])
    q = q[q["yes_ask"] - q["yes_bid"] <= MAX_SPREAD]
    mid = (q["yes_bid"] + q["yes_ask"]) / 2
    b = first_bets(df)
    won = b["y"].where(b["side"] == "yes", 1 - b["y"])
    pnl = 100 * (won - b["price"] - b["price"].map(fee)).astype(float)
    by_name = pnl.groupby(b["series_ticker"]).mean()
    out = {"markets": int(df["ticker"].nunique()), "rows": len(q), "bets": len(b), "won": int(won.sum()),
           "names": int(b["series_ticker"].nunique()),
           "brier_kalshi": float(((mid - q["y"]) ** 2).mean()) if len(q) else float("nan"),
           "brier_model": float(((q["p_yes"] - q["y"]) ** 2).mean()) if len(q) else float("nan"),
           "cents": float(pnl.mean()) if len(b) else float("nan"),
           "cents_by_name": float(by_name.mean()) if len(b) else float("nan"),
           "worst_name": (str(by_name.idxmin()), float(by_name.min())) if len(b) else None}
    out["passed"] = bool(len(b) and out["cents"] >= PASS_CENTS and out["cents_by_name"] >= PASS_CENTS
                         and out["brier_model"] < out["brier_kalshi"])
    return out


def results_for(tickers: set[str], c: Client | None = None) -> dict[str, str]:
    c, res = c or Client(), {}
    for s in sorted({t.split("-")[0] for t in tickers}):
        for m in list(c.historical_markets(series_ticker=s)) + list(c.markets(series_ticker=s, status="settled")):
            if m.get("result") in ("yes", "no") and m.get("ticker") in tickers:
                res[m["ticker"]] = m["result"]
    return res


def score_month(month: str, use_r2: bool, replay: bool = False, c: Client | None = None) -> list[str]:
    table = REPLAY if replay else TABLE
    frames = [saved_days(table, m, use_r2) for m in (month, next_month(month))]   # logged into the next month too
    df = pd.concat([f for f in frames if len(f)], ignore_index=True) if any(len(f) for f in frames) else pd.DataFrame()
    df = df[df["month"] == month] if len(df) else df
    if df.empty:
        return [f"No card spend paper rows for {month} markets{' (replay)' if replay else ''}."]
    res = results_for(set(df["ticker"]), c)
    missing = sorted(set(df["ticker"]) - set(res))
    r = score(df, res)
    tag = " (REPLAY with today's code, not a clean test)" if replay else ""
    lines = [f"# Card spend paper run, {month} markets: {'PASS' if r['passed'] else 'FAIL'}{tag}"
             + (" (PARTIAL)" if missing else ""), "",
             f"Days logged: {df['date'].nunique()} ({df['date'].min()} to {df['date'].max()}). "
             f"{r['markets']} settled markets priced on eligible days, {len(missing)} not settled yet.", "",
             "| | Result | Needed |", "| --- | --- | --- |",
             f"| Average per contract, after fees | {r['cents']:+.1f}c | {PASS_CENTS:.0f}c or more |",
             f"| Same, each company/array weighted equally | {r['cents_by_name']:+.1f}c | {PASS_CENTS:.0f}c or more |",
             f"| Error score, model vs Kalshi | {r['brier_model']:.4f} vs {r['brier_kalshi']:.4f} | model lower |", "",
             f"{r['bets']} paper bets on {r['names']} companies/arrays, {r['won']} won."
             + (f" Worst: {r['worst_name'][0]} {r['worst_name'][1]:+.1f}c." if r["worst_name"] else ""),
             f"One month is one draw (the names move together); the verdict on the method needs "
             f"{MONTHS_FOR_VERDICT} settled months.", ""]
    e = df[df["email_pick"].astype(bool)].copy()
    if len(e):
        # the email's picks: the favorite at its ask, first day listed
        e["side"] = e.apply(lambda x: "yes" if x["p_yes"] >= 0.5 else "no", axis=1)
        e["price"] = e.apply(lambda x: x["yes_ask"] if x["side"] == "yes" else
                             (round(1 - x["yes_bid"], 4) if x["yes_bid"] is not None and x["yes_bid"] == x["yes_bid"]
                              else None), axis=1)
        e = e.dropna(subset=["price"])
        x = score(e, res) if len(e) else None
        if x and x["bets"]:
            lines += [f"Emailed picks: {x['bets']} markets, {x['won']} won, {x['cents']:+.1f}c per contract "
                      f"({x['cents_by_name']:+.1f}c by company).", ""]
    b = first_bets(df[df["ticker"].isin(res) & df["eligible"].astype(bool)])
    if len(b):
        lines += ["| Date | Market | Side | Price | Model | Days in | Result |", "| --- | --- | --- | --- | --- | --- | --- |"]
        for x in b.itertuples():
            win = x.p_yes if x.side == "yes" else 1 - x.p_yes
            lines.append(f"| {x.date} | {x.ticker} | {x.side.upper()} | {x.price:.2f} | {win:.2f} | "
                         f"{x.days_known}/{x.days} | {'won' if res[x.ticker] == x.side else 'lost'} |")
    return lines


# ---- command ----

def inputs(dt: str, use_r2: bool):
    part = lambda name: load(store.partition("underlying/carbonarc", dt, name=name), use_r2)  # noqa: E731
    return (load(store.partition("snapshots/markets", dt), use_r2), part("prisms.parquet"), part("arrays.parquet"),
            part("first_prints.parquet"))


def as_of(markets: pd.DataFrame, dt: str) -> datetime:
    ts = pd.to_datetime(markets["snapshot_ts"], utc=True, errors="coerce").max() if "snapshot_ts" in markets else pd.NaT
    return (pd.Timestamp(f"{dt}T11:00:00Z") if pd.isna(ts) else ts).to_pydatetime()


def summary(day: str, df: pd.DataFrame, seen: set[str]) -> list[str]:
    lines = [f"# Card spend paper run {day} (no bets are placed)", "",
             f"{len(df)} markets priced ({int(df['eligible'].sum()) if len(df) else 0} with {MIN_DAYS}+ days in), "
             f"months: {', '.join(sorted(df['month'].unique())) if len(df) else '-'}."]
    picks = df[df["side"].notna()] if len(df) else df
    if len(picks):
        lines += ["", "| Market | Side | Price | Model | Edge | Projection | Days in | New? |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for x in picks.sort_values("edge", ascending=False).itertuples():
            win = x.p_yes if x.side == "yes" else 1 - x.p_yes
            lines.append(f"| {x.ticker} | {x.side.upper()} | {x.price:.2f} | {win:.2f} | {100 * x.edge:+.1f}c | "
                         f"{x.proj:.1f} ± {x.sd:.1f} vs {x.strike:g} | {x.days_known}/{x.days} | "
                         f"{'' if x.ticker in seen else 'new'} |")
    else:
        lines += ["", f"No market has an edge of {100 * MIN_EDGE:.0f}c or more with {MIN_DAYS}+ days in."]
    return lines


def replay(month: str, push: bool) -> list[str]:
    """Rebuild each saved day of `month` with today's code, from R2's daily copies."""
    cfg = remote.config()
    s3 = remote.client(cfg)
    days = sorted({k.split("/")[-2][3:] for k in remote.list_objects(s3, cfg, f"underlying/carbonarc/dt={month}-")
                   if k.endswith("prisms.parquet")})
    nxt = next_month(month)   # the month's markets stay open into the next month
    days += sorted({k.split("/")[-2][3:] for k in remote.list_objects(s3, cfg, f"underlying/carbonarc/dt={nxt}-")
                    if k.endswith("prisms.parquet")})
    out, n = [f"# Card spend replay of {month} (today's code on saved copies; not a clean test)", ""], 0
    for d in days:
        mk, p, ar, first = inputs(d, True)
        if mk is None or p is None:
            out.append(f"- {d}: missing snapshot or catalog")
            continue
        df = build(mk, p, ar, first, d, as_of(mk, d))
        df = df[df["month"] == month]
        rel = store.partition(REPLAY, d)
        store.write_parquet(df, store.DATA / rel)
        if push:
            upload([rel])
        n += len(df)
        out.append(f"- {d}: {len(df)} markets, {int(df['side'].notna().sum()) if len(df) else 0} with an edge"
                   + ("" if first is not None else " (no settled values saved that day: no restatement cut)"))
    return out + ["", f"{n} rows written to {REPLAY}/."]


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py cardpaper")
    ap.add_argument("--push", action="store_true", help="save to R2, and read earlier days from it")
    ap.add_argument("--force", action="store_true", help="redo today even if it is already saved")
    ap.add_argument("--date", help="snapshot date (New York), default today")
    ap.add_argument("--score", metavar="YYYY-MM", help="score the markets of a finished month")
    ap.add_argument("--replay", nargs="?", const=True, metavar="YYYY-MM",
                    help="rebuild a past month from saved copies; with --score, score that rebuild")
    ap.add_argument("--local", action="store_true", help="only read data/, not R2")
    a = ap.parse_args(argv)
    if a.score:
        print("\n".join(score_month(a.score, not a.local, replay=bool(a.replay))))
        return 0
    if isinstance(a.replay, str):
        print("\n".join(replay(a.replay, a.push)))
        return 0
    now = datetime.now(timezone.utc)
    dt = a.date or today_ny(now)
    rel = store.partition(TABLE, dt)
    if a.push and not a.force:
        cfg = remote.config()
        if remote.list_objects(remote.client(cfg), cfg, rel):
            print(f"Card spend paper run {dt}: already saved.")
            return 0
    mk, p, ar, first = inputs(dt, a.push or not a.local)
    if mk is None or p is None:
        raise SystemExit(f"cardpaper: no snapshot or Carbon Arc catalog for {dt}")
    df = build(mk, p, ar, first, dt, as_of(mk, dt))
    earlier = saved_days(TABLE, dt[:7], a.push)
    earlier = earlier[earlier["date"] < dt] if len(earlier) else earlier
    seen = set(first_bets(earlier)["ticker"]) if len(earlier) else set()
    store.write_parquet(df, store.DATA / rel)
    if a.push:
        upload([rel])
    print("\n".join(summary(dt, df, seen)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
