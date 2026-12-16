"""How far Carbon Arc revises a month after Kalshi settles on it, and whether the haircut would have helped.

    python update.py revisions [--date YYYY-MM-DD] [--push] [--copies 2026-12-07 2026-12-08 ...] [--explore]

Kalshi pays card spend markets on the first value Carbon Arc publishes for a completed month (about 5 days
after month end; "preliminary values and routine panel restatements are excluded"). Carbon Arc keeps revising
the month afterwards. This prints:

- every settled (series, month): Kalshi's value, Carbon Arc's current value and the gap, with a summary by month;
- a backtest of the monthly level forecast: predicting month m's first print from month m-1 by (a) Carbon Arc's
  current value for m-1, as the unadjusted model does, (b) that less the series' m-1 gap, i.e. Kalshi's own
  m-1 value, as the adjusted model does;
- with --copies, how each month's value moved between saved daily catalog copies (underlying/carbonarc/dt=*/).
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone

import pandas as pd

from . import carbonarc, store
from .client import Client
from .screen import load
from .snapshot import today_ny, upload

log = logging.getLogger("revisions")


def summary(g: pd.DataFrame) -> pd.DataFrame:
    g = g.dropna(subset=["gap"])
    return g.groupby("month")["gap"].agg(n="count", median="median", mean="mean", sd="std", lo="min", hi="max") \
        .round(2).reset_index()


def backtest(g: pd.DataFrame) -> pd.DataFrame:
    """Month m's Kalshi value predicted from month m-1, per series: error of each predictor."""
    g = g.dropna(subset=["gap"]).sort_values(["series_ticker", "month"])
    prev = g.groupby("series_ticker").shift(1)
    out = pd.DataFrame({"series_ticker": g["series_ticker"], "month": g["month"], "kalshi": g["kalshi"],
                        "prev_month": prev["month"], "err_current": g["kalshi"] - prev["carbon_arc"],
                        "err_adjusted": g["kalshi"] - prev["kalshi"]})
    return out.dropna(subset=["prev_month"])


def history(first: pd.DataFrame, prisms: pd.DataFrame, arrays: pd.DataFrame) -> dict[str, pd.Series]:
    """series ticker -> Carbon Arc's monthly values (current, revised) for the company or array it settles on."""
    out = {}
    for r in first.drop_duplicates("series_ticker").itertuples():
        if r.kind == "prism":
            rows = carbonarc.entity_rows(prisms, r.entity, None if pd.isna(r.prism) else r.prism)
            h = rows[rows["series"] == "hist_yoy"].drop_duplicates("period", keep="last").set_index("period")["value"]
        else:
            a = arrays[arrays["array"].str.lower() == str(r.array).lower()] if arrays is not None else pd.DataFrame()
            h = a.drop_duplicates("month", keep="last").set_index("month")["value"] if len(a) else pd.Series(dtype=float)
        out[r.series_ticker] = h.dropna().sort_index()
    return out


def rescore(bt: pd.DataFrame, hist: dict[str, pd.Series], gap_sd: float) -> pd.DataFrame:
    """z of each backtest miss against the model's whole-month SD (12 monthly values before the month, widened
    by the revision spread): how often a miss went past 2 and 2.5 SD, vs 4.6% and 1.2% for a normal curve."""
    out = bt.copy()
    sds = []
    for r in bt.itertuples():
        h = hist.get(r.series_ticker, pd.Series(dtype=float))
        h = h[h.index < r.month].tail(12)
        sds.append(float(h.std()) if len(h) >= 3 else float("nan"))
    out["sd_month"] = sds
    out["sd_model"] = (out["sd_month"] ** 2 + gap_sd ** 2) ** 0.5
    out["z"] = out["err_adjusted"] / out["sd_model"]
    return out


def copies(use_r2: bool, days: list[str]) -> pd.DataFrame:
    """Each (array or company, month) value in every saved daily catalog copy, one column per copy."""
    out = []
    for d in days:
        p = load(store.partition("underlying/carbonarc", d, name="prisms.parquet"), use_r2)
        a = load(store.partition("underlying/carbonarc", d, name="arrays.parquet"), use_r2)
        if p is not None and len(p):
            h = p[(p["series"] == "hist_yoy") & carbonarc._is_card(p)]
            out.append(pd.DataFrame({"what": h["entity_name"] + " / " + h["prism"], "month": h["period"],
                                     "value": h["value"], "dt": d}))
        if a is not None and len(a):
            out.append(pd.DataFrame({"what": a["array"] + " Array", "month": a["month"], "value": a["value"],
                                     "dt": d}))
    if not out:
        return pd.DataFrame()
    df = pd.concat(out).drop_duplicates(["what", "month", "dt"], keep="last")
    return df.pivot_table(index=["what", "month"], columns="dt", values="value").reset_index()


def explore(markets: pd.DataFrame, prisms: pd.DataFrame) -> list[str]:
    lines = ["## Rules and names", ""]
    m = markets[markets["rules_primary"].fillna("").str.contains("Carbon Arc")]
    for t, g in m.groupby("series_ticker"):
        r = carbonarc.market_rules(g.iloc[0])
        rows = carbonarc.entity_rows(prisms, r["entity"], r.get("prism")) if r and r["kind"] == "prism" else None
        hit = f"{rows['entity_name'].iloc[0]} / {rows['prism'].iloc[0]}" if rows is not None and len(rows) else "-"
        lines.append(f"- {t}: {r} -> {hit}")
    return lines


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py revisions")
    ap.add_argument("--date")
    ap.add_argument("--explore", action="store_true", help="list each series' parsed rules and Carbon Arc match")
    ap.add_argument("--push", action="store_true", help="save the settled values read from Kalshi to R2 if not there")
    ap.add_argument("--entity", action="append", default=[], help="print this company's daily YoY points")
    ap.add_argument("--copies", nargs="*", default=[], help="catalog copy dates (YYYY-MM-DD) to compare")
    a = ap.parse_args(argv)
    dt = a.date or today_ny(datetime.now(timezone.utc))
    p = load(store.partition("underlying/carbonarc", dt, name="prisms.parquet"), True)
    ar = load(store.partition("underlying/carbonarc", dt, name="arrays.parquet"), True)
    if p is None:
        cat = carbonarc.catalog()
        p, ar = carbonarc.prism_rows(cat), carbonarc.array_rows(cat)
    mk = load(store.partition("snapshots/markets", dt), True)
    first = load(store.partition("underlying/carbonarc", dt, name="first_prints.parquet"), True)
    if first is None:
        first = carbonarc.first_prints(Client(), mk)
        if a.push:
            rel = store.partition("underlying/carbonarc", dt, name="first_prints.parquet")
            store.write_parquet(first, store.DATA / rel)
            upload([rel])
    g = carbonarc.gaps(first, p, ar)
    per, pooled, sd = carbonarc.haircuts(g)
    lines = [f"# Carbon Arc revisions {dt}", "",
             f"{len(g)} settled series x months, {g['gap'].notna().sum()} matched to Carbon Arc. Haircut used by the "
             f"screen: each series' latest gap; {pooled if pooled is None else round(pooled, 2)} (median) for series "
             f"with none; gap SD {sd:.2f}.", ""]
    with pd.option_context("display.width", 220, "display.max_rows", 1000):
        lines += ["## Gap by month (Carbon Arc now minus Kalshi's settled value)", "", "```",
                  summary(g).to_string(index=False), "```", ""]
        bt = backtest(g)
        if len(bt):
            mae = bt[["err_current", "err_adjusted"]].abs().mean()
            bias = bt[["err_current", "err_adjusted"]].mean()
            lines += ["## Backtest: next month's Kalshi value from last month's", "",
                      f"{len(bt)} cases. Mean error (Kalshi minus forecast): current {bias['err_current']:+.2f}, "
                      f"adjusted {bias['err_adjusted']:+.2f}. Mean absolute error: current "
                      f"{mae['err_current']:.2f}, adjusted {mae['err_adjusted']:.2f}.", "",
                      "```", bt.groupby("month")[["err_current", "err_adjusted"]].agg(["mean", "std", "count"])
                      .round(2).to_string(), "```", ""]
            rs = rescore(bt, history(first, p, ar), sd).dropna(subset=["z"])
            if len(rs):
                z = rs["z"].abs()
                lines += ["## Re-scored: last month's Kalshi value as the forecast, model SD for a whole month", "",
                          f"{len(rs)} cases. Misses past 2 SD: {(z > 2).mean():.1%} (normal 4.6%); past 2.5 SD: "
                          f"{(z > 2.5).mean():.1%} (normal 1.2%); past 3 SD: {(z > 3).mean():.1%} (normal 0.3%). "
                          f"Misses up: {(rs['z'] > 2).mean():.1%} past +2 SD; down: {(rs['z'] < -2).mean():.1%} "
                          "past -2 SD.", "", "```",
                          rs.sort_values("z")[["series_ticker", "month", "kalshi", "err_adjusted", "sd_month",
                                               "sd_model", "z"]].round(2).to_string(index=False), "```", ""]
        lines += ["## Every settled month", "", "```",
                  g[["series_ticker", "month", "match", "kalshi", "carbon_arc", "gap"]]
                  .sort_values(["series_ticker", "month"]).to_string(index=False), "```"]
        if a.copies:
            cp = copies(True, a.copies)
            cols = [d for d in a.copies if d in cp]
            if len(cols) > 1:
                cp["move"] = cp[cols[-1]] - cp[cols[0]]
                moved = cp[cp["move"].abs() > 1e-6]
                lines += ["", f"## Card spend moves between copies {cols[0]} and {cols[-1]}: {len(moved)} of {len(cp)} "
                          "(what, month) changed", "", "```", moved.sort_values("month").tail(80).to_string(index=False),
                          "```"]
    if a.explore:
        lines += [""] + explore(mk, p)
    for e in a.entity:
        lines += ["", f"## Daily YoY: {e}", "", "```", daily(p, e).to_string(index=False), "```"]
        rows = carbonarc.entity_rows(p, e, None)
        h = rows[rows["series"] == "hist_yoy"].drop_duplicates("period", keep="last")
        lines += ["monthly: " + ", ".join(f"{x} {v:.1f}" for x, v in zip(h["period"].tail(15), h["value"].tail(15)))]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())


def daily(prisms: pd.DataFrame, entity: str, prism: str | None = None) -> pd.DataFrame:
    """One company's daily YoY points (mtd_yoy) for the current month, for checking the projection."""
    rows = carbonarc.entity_rows(prisms, entity, prism)
    d = rows[rows["series"] == "mtd_yoy"][["period", "value"]].drop_duplicates("period", keep="last")
    return d.sort_values("period").reset_index(drop=True)
