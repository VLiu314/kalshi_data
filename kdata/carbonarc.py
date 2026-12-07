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
    if a.push:
        upload(written)
    lines = [f"# Carbon Arc Prisms {dt}", "",
             f"{len(cat.get('prisms') or [])} prisms, {p['entity_name'].nunique()} entities, "
             f"{len(cat.get('arrays') or [])} arrays."]
    if a.explore:
        cc = p[p["insight"].fillna("").str.contains("Card", case=False)]
        lines.append(f"Card-spend rows: {len(cc)}; prisms: {sorted(cc['prism'].unique())[:60]}")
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
_ARRAY_RE = re.compile(r"value of the Carbon Arc (.+?) Array is", re.I)
_MONTH_RE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December) "
                       r"(\d{4})")


def parse_rules(rules: str) -> dict | None:
    """{'kind': 'prism'|'array', 'entity', 'prism' | 'array', 'month': 'YYYY-MM'} from rules_primary."""
    rules = rules or ""
    mo = _MONTH_RE.search(rules)
    if not mo:
        return None
    month = f"{mo.group(2)}-{list(calendar.month_name).index(mo.group(1)):02d}"
    m = _PRISM_RE.search(rules)
    if m:
        return {"kind": "prism", "entity": m.group(1).strip(), "prism": m.group(2).strip(), "month": month}
    m = _ARRAY_RE.search(rules)
    if m:
        return {"kind": "array", "array": m.group(1).strip(), "month": month}
    return None


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def project(ent: pd.DataFrame, month: str) -> dict | None:
    """Projected final month value for one entity's rows (series mtd_yoy / hist_yoy) of one prism.

    hist_yoy for an unfinished month is cumulative: this month's spend so far over all of last year's month
    (x100), so it only grows. Each mtd_yoy point is one day's YoY. With known share W of last year's month
    (estimated as partial / mean daily YoY so far), the final value is partial + (1 - W) x Y, where Y is the
    average daily YoY over the days left: centred on this month's daily average, with the SD of the last 12
    monthly values (deliberately wide: it covers level shifts, not just daily noise)."""
    hist = ent[ent["series"] == "hist_yoy"].drop_duplicates("period", keep="last").set_index("period")["value"].dropna()
    mtd = ent[(ent["series"] == "mtd_yoy") & ent["period"].astype(str).str.startswith(month)] \
        .drop_duplicates("period", keep="last")["value"].dropna()
    if month not in hist.index:
        return None
    partial = float(hist[month])
    through = str(ent["data_through"].dropna().max() or "")
    days = calendar.monthrange(int(month[:4]), int(month[5:]))[1]
    full = hist.drop(month, errors="ignore").tail(12)
    sd_m = float(full.std()) if len(full) >= 3 else None
    complete = through >= f"{month}-{days:02d}"
    if complete or not len(mtd):
        return {"partial": partial, "final": partial, "sd": 0.0 if complete else None, "known_share": 1.0 if complete
                else None, "days_known": len(mtd), "days": days, "through": through}
    y = float(mtd.mean())
    w = min(max(partial / y, 0.0), 1.0) if y > 0 else len(mtd) / days
    rest = 1 - w
    mu_y = y if len(mtd) >= 7 else (float(full.iloc[-1]) if len(full) else y)
    return {"partial": partial, "final": partial + rest * mu_y, "sd": rest * sd_m if sd_m is not None else None,
            "known_share": w, "days_known": len(mtd), "days": days, "through": through, "mtd_avg": y}


def annotate(markets: pd.DataFrame, prisms: pd.DataFrame | None, arrays: pd.DataFrame | None) -> pd.DataFrame:
    df = markets.copy()
    for c in ("cc_line", "p_fav", "basis"):
        if c not in df:
            df[c] = None
    if prisms is None or prisms.empty or df.empty or "rules_primary" not in df:
        return df
    for i, m in df.iterrows():
        r = parse_rules(str(m.get("rules_primary") or ""))
        k = m.get("floor_strike")
        if not r or k is None or pd.isna(k) or m.get("strike_type") not in ("greater", "greater_or_equal"):
            continue
        if r["kind"] == "prism":
            rows = prisms[(prisms["prism"].str.lower() == r["prism"].lower())
                          & (prisms["entity_name"].str.lower() == r["entity"].lower())]
            if len(rows):   # a title can appear in more than one prism (cuts); take the freshest
                pid = rows.sort_values("data_through").iloc[-1]["prism_id"]
                rows = rows[rows["prism_id"] == pid]
            projs = [project(rows, r["month"])] if len(rows) else []
            label = f"{r['entity']} ({r['prism']})"
        else:
            src = arrays[arrays["array"].str.lower() == r["array"].lower()]["source_prism_id"] \
                if arrays is not None and len(arrays) else pd.Series(dtype=str)
            if src.empty:
                continue
            rows = prisms[prisms["prism_id"] == src.iloc[0]]
            projs = [project(g, r["month"]) for _, g in rows.groupby("entity_name")]
            label = f"{r['array']} Array ({len(projs)} companies, equal weight)"
        projs = [p for p in projs if p]
        if not projs:
            continue
        final = sum(p["final"] for p in projs) / len(projs)
        partial = sum(p["partial"] for p in projs) / len(projs)
        sds = [p["sd"] for p in projs if p["sd"] is not None]
        sd = sum(sds) / len(sds) if len(sds) == len(projs) else None   # assume they move together: wide
        p0 = projs[0]
        line = (f"Carbon Arc {label}: {p0['days_known']}/{p0['days']} days in (data through {p0['through']}), "
                f"month so far {partial:.1f} index pts, projected final {final:.1f}")
        df.at[i, "basis"] = (f"proj {final:.1f}" + (f" ± {sd:.1f}" if sd else "")
                             + f" ({p0['days_known']}/{p0['days']} days in)")
        if sd:
            z = (final - float(k)) / sd
            line += f" (SD {sd:.1f}); strike {float(k):g} is {abs(z):.1f} SD {'below' if z > 0 else 'above'}"
            py = _phi(z)
        elif sd == 0:
            line += f"; month complete, strike {float(k):g}"
            py = 1.0 if final > float(k) else 0.0
        else:
            py = None
        if py is not None:
            pf = py if m.get("fav_side") == "yes" else 1 - py
            df.at[i, "p_fav"] = pf
            pct = ">99.9" if pf > 0.999 else ("<0.1" if pf < 0.001 else f"{100 * pf:.1f}")
            line += f"; model: {str(m.get('fav_side')).upper()} wins {pct}% before revisions"
        df.at[i, "cc_line"] = line
    return df


# ---- match report: does every card spend market find its Carbon Arc series, and do past settles agree? ----

def match(r: dict, prisms: pd.DataFrame, arrays: pd.DataFrame) -> tuple[str | None, float | None]:
    """(what it matched, Carbon Arc's value for r['month']) or (None, None)."""
    if r["kind"] == "prism":
        rows = prisms[(prisms["prism"].str.lower() == r["prism"].lower())
                      & (prisms["entity_name"].str.lower() == r["entity"].lower()) & (prisms["series"] == "hist_yoy")]
        if rows.empty:
            return None, None
        pid = rows.sort_values("data_through").iloc[-1]["prism_id"]
        v = rows[(rows["prism_id"] == pid) & (rows["period"] == r["month"])]["value"]
        return f"{r['entity']} / {r['prism']}", (float(v.iloc[-1]) if len(v) else None)
    a = arrays[arrays["array"].str.lower() == r["array"].lower()]
    if a.empty:
        return None, None
    v = a[a["month"] == r["month"]]["value"].dropna()
    return f"{r['array']} Array", (float(v.iloc[-1]) if len(v) else None)


def match_report(c, markets: pd.DataFrame, prisms: pd.DataFrame, arrays: pd.DataFrame) -> list[str]:
    lines = ["## Match report", ""]
    m = markets[markets["rules_primary"].fillna("").str.contains("Carbon Arc")]
    series = sorted(m["series_ticker"].dropna().unique())
    ok, bad, other, by_series = 0, [], [], {}
    for t, g in m.groupby("series_ticker"):
        r = parse_rules(str(g["rules_primary"].iloc[0]))
        if not r:
            other.append(f"{t}: {str(g['rules_primary'].iloc[0])[:110]}")
            continue
        by_series[t] = r
        what, _ = match(r, prisms, arrays)
        if what:
            ok += 1
        else:
            bad.append(f"{t}: wants {r}")
    lines += [f"Open Carbon Arc markets: {len(m)} in {len(series)} series. Matched {ok} series; "
              f"no match {len(bad)}; rules not a monthly prism/array {len(other)}.", ""]
    lines += ["No match:"] + [f"- {b}" for b in bad] + [""] if bad else []
    lines += ["Other rule types (not modeled):"] + [f"- {o}" for o in other] + [""] if other else []
    # past settles vs Carbon Arc's monthly value
    rows = []
    for t in by_series:
        for mk in c.markets(series_ticker=t, status="settled"):
            # older settled markets word the rules differently ("Carbon Arc Delta Air Lines Credit Card Spend
            # (November 2026)"): reuse the series' company/prism and take only the month from them
            mo = _MONTH_RE.search(mk.get("rules_primary") or "")
            r = parse_rules(mk.get("rules_primary") or "") or (
                {**by_series[t], "month": f"{mo.group(2)}-{list(calendar.month_name).index(mo.group(1)):02d}"}
                if mo else None)
            ev = mk.get("expiration_value")
            try:
                ev = float(str(ev).replace(",", ""))
            except (TypeError, ValueError):
                continue
            if not r:
                continue
            what, v = match(r, prisms, arrays)
            rows.append((t, r["month"], what, ev, v))
    df = pd.DataFrame(rows, columns=["series", "month", "match", "kalshi", "carbon_arc"]).drop_duplicates()
    if len(df):
        df["diff"] = df["carbon_arc"] - df["kalshi"]
        lines += [f"Settled markets with a value: {len(df)} (series x month). Carbon Arc's current number vs the "
                  f"value Kalshi settled on (a difference = revised since settlement, or wrong match):", "",
                  "```", df.sort_values(["month", "series"]).to_string(index=False), "```"]
    return lines
