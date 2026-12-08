"""How far Carbon Arc revises a month after Kalshi settles on it.

    python update.py revisions [--explore]

Kalshi pays card spend markets on an early Carbon Arc print; Carbon Arc keeps revising the month afterwards
(so far always upward). This compares, for every settled card spend market Kalshi lists, the value Kalshi
settled on with Carbon Arc's current value for that month, and how each month's value moved between the
daily catalog copies saved in R2 (underlying/carbonarc/dt=*/).
"""
from __future__ import annotations

import argparse
import calendar
import logging
import sys
from datetime import datetime, timezone

import pandas as pd

from . import carbonarc, store
from .client import Client
from .screen import load
from .snapshot import today_ny

log = logging.getLogger("revisions")


def _month(rules: str) -> str | None:
    mo = carbonarc._MONTH_RE.search(rules or "")
    return f"{mo.group(2)}-{list(calendar.month_name).index(mo.group(1)):02d}" if mo else None


def explore(c: Client, markets: pd.DataFrame, prisms: pd.DataFrame, arrays: pd.DataFrame) -> list[str]:
    lines = ["## Explore", ""]
    m = markets[markets["rules_primary"].fillna("").str.contains("Carbon Arc")]
    seen = set()
    for t, g in m.groupby("series_ticker"):
        r = str(g["rules_primary"].iloc[0])
        shape = (carbonarc.parse_rules(r) or {}).get("kind", "other") + ("-array" if "Array" in r else "")
        if shape in seen:
            continue
        seen.add(shape)
        x = g.iloc[0]
        lines += [f"### open {t} ({shape})", f"primary: {r}", f"secondary: {x.get('rules_secondary')}",
                  f"close {x.get('close_time')} exp {x.get('expiration_time')} latest_exp "
                  f"{x.get('latest_expiration_time')}", ""]
    for t in ("KXBIGBOXARRAY", "KXBBYCC", "KXMCDCC"):
        s = list(c.markets(series_ticker=t, status="settled", max_pages=1))[:2]
        for mk in s:
            lines += [f"### settled {mk.get('ticker')}", f"primary: {mk.get('rules_primary')}",
                      f"secondary: {mk.get('rules_secondary')}",
                      "times: " + ", ".join(f"{k}={mk.get(k)}" for k in ("open_time", "close_time", "expiration_time",
                                                                          "settlement_ts", "latest_expiration_time")),
                      f"expiration_value={mk.get('expiration_value')} result={mk.get('result')}", ""]
    # entity names that look like the new wording's company names
    for name in ("Best Buy", "McDonald", "Walmart", "Amazon", "Delta"):
        e = prisms[prisms["entity_name"].fillna("").str.contains(name, case=False)]
        lines.append(f"entity ~{name}: " + "; ".join(sorted({f"{a} / {b} ({d})" for a, b, d in
                                                              zip(e["entity_name"], e["prism"], e["data_through"])})))
    # is an array the equal-weight mean of its source prism's companies?
    lines.append("")
    for a, g in arrays.groupby("array"):
        src = g["source_prism_id"].iloc[0]
        h = prisms[(prisms["prism_id"] == src) & (prisms["series"] == "hist_yoy")]
        mean = h.groupby("period")["value"].mean()
        n = h["entity_name"].nunique()
        tail = g.sort_values("month").tail(6)
        lines.append(f"array {a} ({n} cos, through {g['data_through'].iloc[0]}): " + ", ".join(
            f"{mo} {v:.2f} vs mean {mean.get(mo, float('nan')):.2f}" for mo, v in zip(tail["month"], tail["value"])))
    return lines


def gaps(c: Client, markets: pd.DataFrame, prisms: pd.DataFrame, arrays: pd.DataFrame) -> pd.DataFrame:
    """One row per settled (series, month): Kalshi's settled value vs Carbon Arc's current value."""
    m = markets[markets["rules_primary"].fillna("").str.contains("Carbon Arc")]
    rows = []
    for t, g in m.groupby("series_ticker"):
        r0 = carbonarc.parse_rules(str(g["rules_primary"].iloc[0]))
        settled = list(c.historical_markets(series_ticker=t)) + list(c.markets(series_ticker=t, status="settled"))
        for mk in settled:
            month = _month(mk.get("rules_primary") or "")
            try:
                ev = float(str(mk.get("expiration_value")).replace(",", ""))
            except (TypeError, ValueError):
                continue
            if not month:
                continue
            r = carbonarc.parse_rules(mk.get("rules_primary") or "") or (r0 and {**r0, "month": month})
            what, v = carbonarc.match(r, prisms, arrays) if r else (None, None)
            rows.append({"series": t, "kind": (r or {}).get("kind"), "month": month, "settled_at":
                         mk.get("settlement_ts") or mk.get("close_time"), "kalshi": ev, "carbon_arc": v,
                         "match": what})
    df = pd.DataFrame(rows, columns=["series", "kind", "month", "settled_at", "kalshi", "carbon_arc", "match"])
    df = df.drop_duplicates(["series", "month"])
    df["gap"] = df["carbon_arc"] - df["kalshi"]
    return df.sort_values(["month", "series"]).reset_index(drop=True)


def copies(use_r2: bool, days: list[str]) -> pd.DataFrame:
    """Each (array or company, month) value in every saved daily catalog copy, one column per copy."""
    out = []
    for d in days:
        p = load(store.partition("underlying/carbonarc", d, name="prisms.parquet"), use_r2)
        a = load(store.partition("underlying/carbonarc", d, name="arrays.parquet"), use_r2)
        if p is not None and len(p):
            h = p[p["series"] == "hist_yoy"]
            out.append(pd.DataFrame({"what": h["entity_name"] + " / " + h["prism"], "month": h["period"],
                                     "value": h["value"], "dt": d}))
        if a is not None and len(a):
            out.append(pd.DataFrame({"what": a["array"] + " Array", "month": a["month"], "value": a["value"],
                                     "dt": d}))
    if not out:
        return pd.DataFrame()
    df = pd.concat(out).drop_duplicates(["what", "month", "dt"], keep="last")
    return df.pivot_table(index=["what", "month"], columns="dt", values="value").reset_index()


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py revisions")
    ap.add_argument("--date")
    ap.add_argument("--explore", action="store_true")
    ap.add_argument("--copies", nargs="*", default=[], help="catalog copy dates (YYYY-MM-DD) to compare")
    a = ap.parse_args(argv)
    dt = a.date or today_ny(datetime.now(timezone.utc))
    use_r2 = True
    p = load(store.partition("underlying/carbonarc", dt, name="prisms.parquet"), use_r2)
    ar = load(store.partition("underlying/carbonarc", dt, name="arrays.parquet"), use_r2)
    if p is None:
        cat = carbonarc.catalog()
        p, ar = carbonarc.prism_rows(cat), carbonarc.array_rows(cat)
    mk = load(store.partition("snapshots/markets", dt), use_r2)
    c = Client()
    lines = [f"# Carbon Arc revisions {dt}", ""]
    if a.explore:
        lines += explore(c, mk, p, ar)
    g = gaps(c, mk, p, ar)
    with pd.option_context("display.width", 200, "display.max_rows", 500):
        lines += ["", f"## Settled vs current ({len(g)} series x month)", "", "```", g.to_string(index=False), "```"]
        if a.copies:
            cp = copies(use_r2, a.copies)
            if len(cp):
                cols = [d for d in a.copies if d in cp]
                cp["move"] = cp[cols[-1]] - cp[cols[0]] if len(cols) > 1 else 0.0
                moved = cp[cp["move"].abs() > 1e-6]
                lines += ["", f"## Moves between copies {cols[0]} and {cols[-1]}: {len(moved)} of {len(cp)} "
                          "(what, month) changed", "", "```", moved.sort_values("month").tail(80).to_string(index=False),
                          "```"]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
