"""Carbon Arc Prisms: the data Kalshi's credit card spend markets settle on.

    python update.py carbonarc [--push] [--date YYYY-MM-DD]

Reads the whole live Prisms catalog in one call: GET https://api.carbonarc.co/v2/public-prisms (no key needed;
with CARBONARC_API_TOKEN set it reads the same catalog through the authenticated /v2/prisms/catalog). Values
are relative: year-over-year index levels (100 = flat vs last year) and shares, never dollars.

Writes underlying/carbonarc/dt=YYYY-MM-DD/:
    catalog.json     the raw response
    prisms.parquet   one row per (prism, entity, series, period): prism_id, prism, category, data_through,
                     entity_name, series (mtd_yoy = daily points in the latest month, hist_yoy = monthly),
                     period, value
    arrays.parquet   one row per (array, month): array_id, array, data_through, month, value
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone

import pandas as pd

from . import http, store
from .snapshot import today_ny, upload

log = logging.getLogger("carbonarc")

HOST = "https://api.carbonarc.co"


def catalog(get=http.get) -> dict:
    token = (os.environ.get("CARBONARC_API_TOKEN") or "").strip()
    if token:
        try:
            return get(f"{HOST}/v2/prisms/catalog", headers={"Authorization": f"Bearer {token}"}).json()
        except Exception as e:   # fall back to the public copy of the same catalog
            log.warning("authenticated catalog failed (%s); using the public one", type(e).__name__)
    return get(f"{HOST}/v2/public-prisms").json()


def prism_rows(cat: dict) -> pd.DataFrame:
    rows = []
    for p in cat.get("prisms") or []:
        for e in p.get("entities") or []:
            for series in ("mtd_yoy", "hist_yoy", "mtd_share", "hist_share"):
                for pt in e.get(series) or []:
                    rows.append({"prism_id": p.get("prism_id"), "prism": p.get("title"), "category": p.get("category"),
                                 "insight": p.get("insight_label"), "data_through": p.get("data_through"),
                                 "entity_id": e.get("entity_id"), "entity_name": e.get("entity_name"),
                                 "series": series, "period": pt.get("date") or pt.get("month"),
                                 "value": pt.get("value")})
    cols = ["prism_id", "prism", "category", "insight", "data_through", "entity_id", "entity_name", "series",
            "period", "value"]
    return pd.DataFrame(rows, columns=cols)


def array_rows(cat: dict) -> pd.DataFrame:
    rows = [{"array_id": a.get("array_id"), "array": a.get("title"), "source_prism_id": a.get("source_prism_id"),
             "data_through": a.get("data_through"), "month": pt.get("month"), "value": pt.get("value")}
            for a in cat.get("arrays") or [] for pt in a.get("level") or []]
    return pd.DataFrame(rows, columns=["array_id", "array", "source_prism_id", "data_through", "month", "value"])


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py carbonarc")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--date")
    ap.add_argument("--explore", action="store_true", help="print the catalog's structure for a few prisms")
    ap.add_argument("--no-first-prints", action="store_true", help="skip reading Kalshi's settled card spend values")
    ap.add_argument("--match-report", action="store_true",
                    help="check every open card spend market against Carbon Arc, and past settles against its values")
    a = ap.parse_args(argv)
    dt = a.date or today_ny(datetime.now(timezone.utc))
    cat = catalog()
    p, ar = prism_rows(cat), array_rows(cat)
    written = []
    for name, df in (("prisms.parquet", p), ("arrays.parquet", ar)):
        rel = store.partition("underlying/carbonarc", dt, name=name)
        store.write_parquet(df, store.DATA / rel)
        written.append(rel)
    rel = store.partition("underlying/carbonarc", dt, name="catalog.json")
    store.write_json(cat, store.DATA / rel)
    written.append(rel)
    first = None
    if not a.no_first_prints:   # what Kalshi settled past months on, for the revision haircut in the screen
        from .client import Client
        from .screen import load
        mk = load(store.partition("snapshots/markets", dt), a.push)
        if mk is not None and "rules_primary" in mk:
            try:
                first = first_prints(Client(), mk)
            except Exception as e:   # the screen then shows unadjusted card spend odds rather than none
                log.warning("could not read settled card spend values (%s)", e)
            if first is not None:
                rel = store.partition("underlying/carbonarc", dt, name="first_prints.parquet")
                store.write_parquet(first, store.DATA / rel)
                written.append(rel)
    if a.push:
        upload(written)
    lines = [f"# Carbon Arc Prisms {dt}", "",
             f"{len(cat.get('prisms') or [])} prisms, {p['entity_name'].nunique()} entities, "
             f"{len(cat.get('arrays') or [])} arrays."
             + (f" {len(first)} settled card spend months read from Kalshi." if first is not None else "")]
    if a.explore:
        cc = p[p["insight"].fillna("").str.contains("Card", case=False)]
        lines.append(f"Card-spend rows: {len(cc)}; prisms: {sorted(cc['prism'].unique())[:60]}")
        lines.append(f"insight labels: {sorted(p['insight'].dropna().unique())}; categories: "
                     f"{sorted(p['category'].dropna().unique())}")
        lines.append(f"Arrays: {sorted(ar['array'].unique())}")
        lines.append(f"data_through values: {sorted(p['data_through'].dropna().unique())[-5:]}")
        sample = cat["prisms"][0]
        lines.append("Sample prism keys: " + ", ".join(sample.keys()))
        e = (sample.get("entities") or [{}])[0]
        lines.append("Sample entity: " + json.dumps({k: (v[:3] if isinstance(v, list) else v) for k, v in e.items()})[:1500])
        bb = p[p["entity_name"].fillna("").str.contains("Best Buy")]
        lines.append("Best Buy rows:\n" + bb.tail(40).to_string(index=False)[:4000])
        if len(ar):
            lines.append("Array sample:\n" + ar.tail(15).to_string(index=False))
    if a.match_report:
        from .client import Client
        from .screen import load
        mk = load(store.partition("snapshots/markets", dt), True)
        lines += [""] + match_report(Client(), mk, p, ar)
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())


# ---- matching Kalshi markets and projecting the month ----

import calendar  # noqa: E402
import math  # noqa: E402
import re  # noqa: E402

_PRISM_RE = re.compile(r"credit card spend of (.+?) in the [“\"](.+?)[”\"] Prism", re.I)
# newer wording names only the company; the prism is in rules_secondary ("... Historical view of the Airline
# Credit Card Spend Credit Card Prism")
_COMPANY_RE = re.compile(r"credit card spend of (.+?) for the United States", re.I)
_SECONDARY_PRISM_RE = re.compile(r"view of the (.+?) Credit Card Prism", re.I)
_ARRAY_RE = re.compile(r"value of the Carbon Arc (.+?) Array is", re.I)
_MONTH_RE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December) "
                       r"(\d{4})")
_SUFFIX_RE = re.compile(r"\b(inc|co|corp|corporation|company|and company|& co|the|llc|plc|ltd)\b\.?", re.I)

MIN_GAP_SD = 1.0   # floor on the revision uncertainty, index points


def _month(text: str) -> str | None:
    mo = _MONTH_RE.search(text or "")
    return f"{mo.group(2)}-{list(calendar.month_name).index(mo.group(1)):02d}" if mo else None


def parse_rules(rules: str, secondary: str | None = None) -> dict | None:
    """{'kind': 'prism'|'array', 'entity', 'prism' (None if unknown) | 'array', 'month': 'YYYY-MM'}."""
    rules = rules or ""
    month = _month(rules)
    if not month:
        return None
    m = _PRISM_RE.search(rules)
    if m:
        return {"kind": "prism", "entity": m.group(1).strip(), "prism": m.group(2).strip(), "month": month}
    m = _ARRAY_RE.search(rules)
    if m:
        return {"kind": "array", "array": m.group(1).strip(), "month": month}
    m = _COMPANY_RE.search(rules)
    if m:
        s = _SECONDARY_PRISM_RE.search(secondary or "")
        return {"kind": "prism", "entity": m.group(1).strip(), "prism": s.group(1).strip() if s else None,
                "month": month}
    return None


def market_rules(m) -> dict | None:
    """parse_rules for a market row or API dict."""
    get = m.get if hasattr(m, "get") else (lambda k: getattr(m, k, None))
    sec = get("rules_secondary")
    return parse_rules(str(get("rules_primary") or ""), sec if isinstance(sec, str) else None)


def _norm(name: str) -> str:
    s = _SUFFIX_RE.sub(" ", str(name).lower().replace("’", "'"))
    return re.sub(r"[^a-z0-9']+", " ", s).strip()


def _is_card(prisms: pd.DataFrame) -> pd.Series:
    text = (prisms["insight"].fillna("") + " " + prisms["category"].fillna("") + " " + prisms["prism"].fillna(""))
    return text.str.contains("card", case=False) & ~prisms["prism"].fillna("").str.contains("Foot Traffic", case=False)


def entity_rows(prisms: pd.DataFrame, entity: str, prism: str | None) -> pd.DataFrame:
    """All rows of one company in one prism (the freshest cut when a title appears in several).

    Names differ between Kalshi and Carbon Arc ("Best Buy" vs "Best Buy Co", "McDonald's" vs "McDonald's
    Corporation"): exact match first, then the same name without company suffixes, then a prefix match."""
    pool = prisms[prisms["prism"].str.lower() == prism.lower()] if prism else pd.DataFrame()
    if pool.empty:
        pool = prisms[_is_card(prisms)]
    names = pool["entity_name"].fillna("")
    want = _norm(entity)
    for hit in (names.str.lower() == entity.lower(), names.map(_norm) == want,
                names.map(_norm).str.startswith(want + " ") | names.map(lambda n: want.startswith(_norm(n) + " "))):
        rows = pool[hit]
        if len(rows):
            pid = rows.sort_values("data_through").iloc[-1]["prism_id"]
            rows = rows[rows["prism_id"] == pid]
            return rows[rows["entity_name"] == rows["entity_name"].iloc[0]]
    return pool.iloc[0:0]


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


RECENT_MONTHS = 3   # months averaged for the "usual" YoY level the rest of the month is blended toward


def project(ent: pd.DataFrame, month: str) -> dict | None:
    """Projected final month value for one entity's rows (series mtd_yoy / hist_yoy) of one prism.

    hist_yoy for an unfinished month is the month so far: this month's spend to date over all of last year's
    month (x100), so it only grows. mtd_yoy is a running month-to-date YoY (spend to date over last year's same
    days): its day-to-day moves shrink as days pile up (median 8.3 points on days 2-3 vs 1.6 by day 12, Dec
    2026), so its latest point is this month's rate so far. Known share W of last year's month = partial / that
    rate; the final value is partial + (1 - W) x Y, where Y is the YoY expected over the days left: a blend of
    this month's rate (weight = share of days in) and the average of the last RECENT_MONTHS full months. Early
    days can be far off the usual level (Dec 2026: most card prisms 5-20 points below their recent months), so
    they don't set the whole rest of the month. The SD is (1 - W) x the spread of the last 12 monthly values,
    widened by half the gap between this month's rate and the recent level.

    Past months are on Carbon Arc's restated panel, which runs above what Kalshi paid on them; annotate takes
    that out of the recent-months part of Y (see there)."""
    hist = ent[ent["series"] == "hist_yoy"].drop_duplicates("period", keep="last").set_index("period")["value"].dropna()
    mtd = ent[(ent["series"] == "mtd_yoy") & ent["period"].astype(str).str.startswith(month)] \
        .drop_duplicates("period", keep="last").sort_values("period")["value"].dropna()
    if month not in hist.index:
        return None
    partial = float(hist[month])
    through = str(ent["data_through"].dropna().max() or "")
    days = calendar.monthrange(int(month[:4]), int(month[5:]))[1]
    full = hist[hist.index < month].tail(12)
    sd_m = float(full.std()) if len(full) >= 3 else None
    complete = through >= f"{month}-{days:02d}"
    if complete or not len(mtd):
        return {"partial": partial, "final": partial, "sd": 0.0 if complete else None, "known_share": 1.0 if complete
                else None, "days_known": days if complete else len(mtd), "days": days, "through": through}
    y = float(mtd.iloc[-1])
    w = min(max(partial / y, 0.0), 1.0) if y > 0 else len(mtd) / days
    rest = 1 - w
    recent_months = list(full.tail(RECENT_MONTHS).index)
    recent = float(full.tail(RECENT_MONTHS).mean()) if len(full) else y
    d = min(len(mtd) / days, 1.0)
    mu_y = d * y + (1 - d) * recent
    sd = rest * math.hypot(sd_m, (y - recent) / 2) if sd_m is not None else None
    return {"partial": partial, "final": partial + rest * mu_y, "sd": sd, "known_share": w, "days_known": len(mtd),
            "days": days, "through": through, "mtd_rate": y, "recent": recent, "recent_months": recent_months,
            "rest_rate": mu_y, "rest": rest, "d": d}


# ---- revisions: Kalshi pays on Carbon Arc's first print, which Carbon Arc later revises (so far upward) ----

def first_prints(c, markets: pd.DataFrame) -> pd.DataFrame:
    """The value Kalshi settled on for every settled month of every card spend series open in `markets`."""
    m = markets[markets["rules_primary"].fillna("").str.contains("Carbon Arc")] if markets is not None else []
    rows = []
    for t, g in (m.groupby("series_ticker") if len(m) else []):
        r0 = market_rules(g.iloc[0])
        if not r0:
            continue
        settled = list(c.historical_markets(series_ticker=t)) + list(c.markets(series_ticker=t, status="settled"))
        for mk in settled:
            # older settled markets word the rules differently ("Carbon Arc Best Buy Credit Card Spend (November
            # 2026)"): take only the month from them and the company/array from the open market
            month = _month(mk.get("rules_primary") or "")
            try:
                ev = float(str(mk.get("expiration_value")).replace(",", ""))
            except (TypeError, ValueError):
                continue
            if month:
                rows.append({"series_ticker": t, "month": month, "kalshi": ev,
                             "settled_at": mk.get("settlement_ts") or mk.get("close_time"),
                             "kind": r0["kind"], "entity": r0.get("entity"), "prism": r0.get("prism"),
                             "array": r0.get("array")})
    cols = ["series_ticker", "month", "kalshi", "settled_at", "kind", "entity", "prism", "array"]
    return pd.DataFrame(rows, columns=cols).drop_duplicates(["series_ticker", "month"]).reset_index(drop=True)


def match(r: dict, prisms: pd.DataFrame, arrays: pd.DataFrame) -> tuple[str | None, float | None]:
    """(what it matched, Carbon Arc's current value for r['month']) or (None, None)."""
    if r["kind"] == "prism":
        rows = entity_rows(prisms, r["entity"], r.get("prism"))
        rows = rows[rows["series"] == "hist_yoy"]
        if rows.empty:
            return None, None
        v = rows[rows["period"] == r["month"]]["value"]
        return (f"{rows['entity_name'].iloc[0]} / {rows['prism'].iloc[0]}",
                float(v.iloc[-1]) if len(v) else None)
    a = arrays[arrays["array"].str.lower() == r["array"].lower()] if arrays is not None and len(arrays) else []
    if not len(a):
        return None, None
    v = a[a["month"] == r["month"]]["value"].dropna()
    return f"{r['array']} Array", (float(v.iloc[-1]) if len(v) else None)


def gaps(first: pd.DataFrame | None, prisms: pd.DataFrame, arrays: pd.DataFrame) -> pd.DataFrame:
    """first_prints plus Carbon Arc's current value for the same month and gap = current - Kalshi."""
    if first is None or first.empty:
        return pd.DataFrame(columns=["series_ticker", "month", "kalshi", "carbon_arc", "match", "gap"])
    out = first.copy()
    found = [match({k: (None if pd.isna(v) else v) for k, v in r.items()}, prisms, arrays)
             for r in out[["kind", "entity", "prism", "array", "month"]].to_dict("records")]
    out["match"] = [w for w, _ in found]
    out["carbon_arc"] = [v for _, v in found]
    out["gap"] = out["carbon_arc"] - out["kalshi"]
    return out


def haircuts(g: pd.DataFrame) -> tuple[dict[str, tuple[float, str]], float | None, float]:
    """({series: (gap, month)} from each series' latest settled month, pooled median gap, gap SD).

    The pooled median (latest settled month of every series) stands in for series with no settled month yet;
    the gap SD is the spread of those latest gaps across series (at least MIN_GAP_SD)."""
    g = g.dropna(subset=["gap"]) if len(g) else g
    if g is None or g.empty:
        return {}, None, MIN_GAP_SD
    last = g.sort_values("month").groupby("series_ticker").tail(1)
    per = {r.series_ticker: (float(r.gap), r.month) for r in last.itertuples()}
    latest = last[last["month"] == last["month"].max()]["gap"]
    sd = float(latest.std()) if len(latest) >= 3 else MIN_GAP_SD
    return per, float(latest.median()), max(sd if sd == sd else MIN_GAP_SD, MIN_GAP_SD)


def series_gaps(g: pd.DataFrame) -> dict[str, dict[str, float]]:
    """{series: {month: gap}} from gaps(): Carbon Arc's restated value minus what Kalshi paid."""
    out: dict[str, dict[str, float]] = {}
    for r in g.dropna(subset=["gap"]).itertuples():
        out.setdefault(r.series_ticker, {})[r.month] = float(r.gap)
    return out


def annotate(markets: pd.DataFrame, prisms: pd.DataFrame | None, arrays: pd.DataFrame | None,
             first: pd.DataFrame | None = None) -> pd.DataFrame:
    """Add cc_line, p_fav (the model, with the history floor), p_curve (normal curve), cc_days and basis.

    Kalshi pays on Carbon Arc's first print for a month. Carbon Arc then restates its panel (Dec 2026: within ~2
    days of settling; nothing moved between restatements), lifting past months by 1-20 points. This month's data
    (month so far, running YoY) is on the current panel, as its first print will be; only the recent-months level
    in the rest-of-month rate is on the restated scale. So the model takes the series' average gap (restated
    minus paid) over those same months off that part: (share of month left) x (1 - share of days in) x gap. A
    series with no settled months uses the median latest gap of all series and adds the spread of gaps to the SD.
    Without `first` nothing is taken off. The win chance is the normal curve at the resulting distance, with its
    loss chance floored at how often past months moved that far (tails.CARD)."""
    from . import tails
    df = markets.copy()
    for c in ("cc_line", "p_fav", "p_curve", "basis", "cc_days", "cc_proj", "cc_sd", "cc_cut"):
        if c not in df:
            df[c] = None
    if prisms is None or prisms.empty or df.empty or "rules_primary" not in df:
        return df
    g = gaps(first, prisms, arrays) if first is not None else pd.DataFrame()
    by_series = series_gaps(g) if len(g) else {}
    _, pooled, gap_sd = haircuts(g) if len(g) else ({}, None, MIN_GAP_SD)
    for i, m in df.iterrows():
        r = market_rules(m)
        k = m.get("floor_strike")
        if not r or k is None or pd.isna(k) or m.get("strike_type") not in ("greater", "greater_or_equal"):
            continue
        if r["kind"] == "prism":
            rows = entity_rows(prisms, r["entity"], r.get("prism"))
            projs = [project(rows, r["month"])] if len(rows) else []
            label = f"{r['entity']} ({rows['prism'].iloc[0]})" if len(rows) else r["entity"]
        else:
            src = arrays[arrays["array"].str.lower() == r["array"].lower()]["source_prism_id"] \
                if arrays is not None and len(arrays) else pd.Series(dtype=str)
            if src.empty:
                continue
            rows = prisms[prisms["prism_id"] == src.iloc[0]]
            projs = [project(g_, r["month"]) for _, g_ in rows.groupby("entity_name")]
            label = f"{r['array']} Array ({len(projs)} companies, equal weight)"
        projs = [p for p in projs if p]
        if not projs:
            continue
        avg = lambda key: sum(p[key] for p in projs) / len(projs)  # noqa: E731
        final, partial = avg("final"), avg("partial")
        sds = [p["sd"] for p in projs if p["sd"] is not None]
        sd = sum(sds) / len(sds) if len(sds) == len(projs) else None   # assume they move together: wide
        p0 = projs[0]
        df.at[i, "cc_days"] = p0["days_known"]
        line = (f"Carbon Arc {label}: {p0['days_known']}/{p0['days']} days in (data through {p0['through']}), "
                f"month so far {partial:.1f} index pts")
        cut, why, extra_sd = None, "", 0.0
        if sd:   # month still running
            weight = avg("rest") * (1 - avg("d"))
            st = str(m.get("series_ticker") or str(m.get("ticker", "")).split("-")[0])
            mine = [v for mo, v in by_series.get(st, {}).items() if mo in p0["recent_months"]]
            if mine:
                gap = sum(mine) / len(mine)
                spread = (pd.Series(mine).std() / math.sqrt(len(mine))) if len(mine) > 1 else MIN_GAP_SD
                cut, extra_sd = weight * gap, weight * max(spread, 0.5)
                why = f"{len(mine)} recent months restated {gap:+.1f} vs Kalshi's payouts"
            elif pooled is not None:
                cut, extra_sd = weight * pooled, weight * gap_sd
                why = f"median restatement {pooled:+.1f} across series"
            line += (f", rest of month at {avg('rest_rate') - (cut / avg('rest') if cut else 0):.1f} YoY (this month "
                     f"so far {avg('mtd_rate'):.1f}, last {RECENT_MONTHS} months {avg('recent'):.1f}"
                     + (f" less {(cut / weight):.1f} restatement" if cut else "") + ", weighted by days in)")
        adj = final - cut if cut is not None else final
        sd_adj = math.hypot(sd, extra_sd) if sd else sd
        line += f", projected final {adj:.1f}" + (f" ({why})" if cut is not None else "")
        df.at[i, "cc_proj"], df.at[i, "cc_sd"], df.at[i, "cc_cut"] = adj, sd_adj, cut
        df.at[i, "basis"] = (f"proj {adj:.1f}" + (f" ± {sd_adj:.1f}" if sd_adj else "")
                             + f" ({p0['days_known']}/{p0['days']} days in)")
        fav = m.get("fav_side")
        if sd:
            z = (adj - float(k)) / sd_adj
            line += f" (SD {sd_adj:.1f}); strike {float(k):g} is {abs(z):.1f} SD {'below' if z > 0 else 'above'}"
            py = _phi(z)
            pc = py if fav == "yes" else 1 - py
            # the favorite loses if the month moves toward the strike: up when the strike is above the projection
            pf = tails.floor_fav(pc, abs(z), tails.CARD["up" if float(k) > adj else "down"])
        elif sd == 0:
            line += f"; month complete, strike {float(k):g}"
            py = 1.0 if final > float(k) else 0.0
            pc = pf = py if fav == "yes" else 1 - py
        else:
            pc = pf = None
        if pf is not None:
            df.at[i, "p_fav"] = pf
            df.at[i, "p_curve"] = pc
            pct = ">99.9" if pf > 0.999 else ("<0.1" if pf < 0.001 else f"{100 * pf:.1f}")
            line += f"; model: {str(fav).upper()} wins {pct}%" + ("" if first is not None else " before revisions")
        df.at[i, "cc_line"] = line
    return df


# ---- match report: does every card spend market find its Carbon Arc series, and do past settles agree? ----

def match_report(c, markets: pd.DataFrame, prisms: pd.DataFrame, arrays: pd.DataFrame) -> list[str]:
    lines = ["## Match report", ""]
    m = markets[markets["rules_primary"].fillna("").str.contains("Carbon Arc")]
    ok, bad, other = 0, [], []
    for t, g in m.groupby("series_ticker"):
        r = market_rules(g.iloc[0])
        if not r:
            other.append(f"{t}: {str(g['rules_primary'].iloc[0])[:110]}")
            continue
        what, _ = match(r, prisms, arrays)
        if what:
            ok += 1
        else:
            bad.append(f"{t}: wants {r}")
    lines += [f"Open Carbon Arc markets: {len(m)} in {m['series_ticker'].nunique()} series. Matched {ok} series; "
              f"no match {len(bad)}; rules not a monthly prism/array {len(other)}.", ""]
    lines += ["No match:"] + [f"- {b}" for b in bad] + [""] if bad else []
    lines += ["Other rule types (not modeled):"] + [f"- {o}" for o in other] + [""] if other else []
    g = gaps(first_prints(c, m), prisms, arrays)
    if len(g):
        with pd.option_context("display.width", 200, "display.max_rows", 500):
            lines += [f"Settled months with a value: {len(g)} (series x month). Carbon Arc's current number vs the "
                      f"first print Kalshi settled on (gap = revised since settlement, or wrong match):", "",
                      "```", g[["series_ticker", "month", "match", "kalshi", "carbon_arc", "gap"]]
                      .sort_values(["month", "series_ticker"]).to_string(index=False), "```"]
    return lines
