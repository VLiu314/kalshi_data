"""IMF PortWatch daily chokepoint transit calls: the settlement source of Kalshi's Strait of Hormuz markets
(and the Suez Canal, Panama Canal and Bab el-Mandeb traffic markets that show up in the Monday scan).

Kalshi's rules read, e.g., "If the number of transit calls through the Strait of Hormuz as reported by the IMF
PortWatch is above 50 from Dec 7, 2026 to Dec 13, 2026" (a weekly sum of daily counts), "If the highest
single-day number of transit calls ... is above 9 from ... to ..." (the week's top day), or "If the highest daily
number ... is at least 5 in Dec 2026" (the month's top day).

Data: PortWatch's public ArcGIS feature service Daily_Chokepoints_Data (no key; LAYER_URL). Fields used: date (epoch ms), portid, portname, n_total (all vessel types). PortWatch updates
weekly (Tuesdays, 9 AM ET), so the latest days of a week are usually not in yet.

    underlying/portwatch/dt=YYYY-MM-DD/daily.parquet   date, portid, portname, n_total (last LOOKBACK_DAYS)

Model (screen): days of the market's window that PortWatch already reports are taken as known; each day still
to come is drawn from the chokepoint's last RECENT_DAYS daily counts. Weekly sums use a normal approximation
(mean and SD of those days, scaled by the days left); "highest day" markets use the share of recent days at or
under the strike, raised to the number of days left.

    python update.py portwatch [--push] [--explore]
"""
from __future__ import annotations

import argparse
import logging
import math
import re
from datetime import datetime, timedelta, timezone

import pandas as pd

from . import http, store
from .snapshot import today_ny, upload

log = logging.getLogger("portwatch")

# Daily chokepoint transit calls. (The dataset 83b1bbc7b3354c5fb1f40673bb8f852e is the sibling Daily_Ports_Data
# layer: port calls by port, not chokepoint transits.)
LAYER_URL = ("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/Daily_Chokepoints_Data/"
             "FeatureServer/0")
LOOKBACK_DAYS)

Model (screen): days of the market's window that PortWatch already reports are taken as known; each day still
to come is drawn from the chokepoint's last RECENT_DAYS daily counts. Weekly sums use a normal approximation
(mean and SD of those days, scaled by the days left); "highest day" markets use the share of recent days at or
under the strike, raised to the number of days left.

    python update.py portwatch [--push] [--explore]
"""
from __future__ import annotations

import argparse
import logging
import math
import re
from datetime import datetime, timedelta, timezone

import pandas as pd

from . import http, store
from .snapshot import today_ny, upload

log = logging.getLogger("portwatch")

ITEM = "83b1bbc7b3354c5fb1f40673bb8f852e"
ITEM_URL = "https://www.arcgis.com/sharing/rest/content/items/{}?f=json"
FALLBACK_URL = ("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/Daily_Chokepoints_Data/"
                "FeatureServer/0")
LOOKBACK_DAYS = 400
RECENT_DAYS = 28
PAGE = 1000
COLS = ["date", "portid", "portname", "n_total"]


# ---- fetch ----

def fetch(since: datetime, get=http.get, url: str | None = None) -> pd.DataFrame:
    url = url or LAYER_URL
    where = f"date >= timestamp '{since:%Y-%m-%d} 00:00:00'"
    rows, off = [], 0
    while True:
        r = get(f"{url}/query", params={"where": where, "outFields": "*", "orderByFields": "date",
                                        "resultOffset": off, "resultRecordCount": PAGE, "f": "json"}, timeout=60)
        js = r.json()
        if "error" in js:
            raise RuntimeError(f"PortWatch query failed: {js['error']}")
        feats = js.get("features") or []
        rows += [f.get("attributes") or {} for f in feats]
        if not feats or not js.get("exceededTransferLimit") and len(feats) < PAGE:
            break
        off += len(feats)
    df = pd.DataFrame(rows, columns=COLS) if rows else pd.DataFrame(columns=COLS)
    df["date"] = pd.to_datetime(df["date"], unit="ms", utc=True).dt.tz_localize(None).dt.normalize()
    df["n_total"] = pd.to_numeric(df["n_total"], errors="coerce")
    return df.dropna(subset=["n_total"]).drop_duplicates(["portid", "date"]).sort_values(["portname", "date"]) \
        .reset_index(drop=True)


# ---- Kalshi rules ----

_RULE = re.compile(
    r"(?P<what>highest single-day number|highest daily number|number) of transit calls through (?:the )?"
    r"(?P<cp>.+?) as reported by (?:the )?IMF PortWatch is (?P<op>above|below|at least|at most|more than|"
    r"less than) (?P<k>[\d,]+(?:\.\d+)?)\s+(?:from (?P<d1>[A-Z][a-z]+ \d{1,2}, \d{4}) to "
    r"(?P<d2>[A-Z][a-z]+ \d{1,2}, \d{4})|in (?P<mon>[A-Z][a-z]+ \d{4}))")


def parse_rules(text: str) -> dict | None:
    """{'kind': 'sum'|'max', 'chokepoint', 'op': '>'|'>='|'<'|'<=', 'k', 'start', 'end'} or None."""
    m = _RULE.search(text or "")
    if not m:
        return None
    op = {"above": ">", "more than": ">", "at least": ">=", "below": "<", "less than": "<", "at most": "<="}[m["op"]]
    if m["mon"]:
        start = pd.Timestamp(datetime.strptime(m["mon"].replace("Sept", "Sep"), "%b %Y")
                             if len(m["mon"].split()[0]) <= 4 else datetime.strptime(m["mon"], "%B %Y"))
        end = start + pd.offsets.MonthEnd(0)
    else:
        start, end = pd.Timestamp(m["d1"]), pd.Timestamp(m["d2"])
    return {"kind": "sum" if m["what"] == "number" else "max", "chokepoint": m["cp"].strip(), "op": op,
            "k": float(m["k"].replace(",", "")), "start": start.normalize(), "end": end.normalize()}


def _series(daily: pd.DataFrame, chokepoint: str) -> pd.DataFrame:
    c = re.sub(r"^the\s+", "", chokepoint.strip().lower())
    names = daily["portname"].fillna("").str.lower().str.replace(r"^the\s+", "", regex=True)
    return daily[names == c].sort_values("date")


def _phi(z: float) -> float:
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def model(daily: pd.DataFrame, r: dict) -> dict | None:
    """Chance of YES plus what it rests on, for one parsed rule."""
    s = _series(daily, r["chokepoint"])
    if s.empty:
        return None
    through = s["date"].max()
    win = s[(s["date"] >= r["start"]) & (s["date"] <= r["end"])]["n_total"]
    days = (r["end"] - r["start"]).days + 1
    left = max(0, (r["end"] - max(through, r["start"] - pd.Timedelta(days=1))).days)
    recent = s[s["date"] > through - pd.Timedelta(days=RECENT_DAYS)]["n_total"].astype(float)
    mu, sd = float(recent.mean()), float(recent.std(ddof=1)) if len(recent) > 1 else 0.0
    k, op = r["k"], r["op"]
    # counts are whole numbers: every rule is "value > t" (for > and >=) or its opposite (for < and <=)
    hi = op in (">", ">=")
    t = math.floor(k) if op in (">", "<=") else math.ceil(k) - 1
    if r["kind"] == "sum":
        known = float(win.sum())
        mean, var_sd = known + left * mu, math.sqrt(left) * sd
        if left == 0 or var_sd == 0:
            p_above = 1.0 if mean > t else 0.0
        else:
            p_above = 1 - _phi((t + 0.5 - mean) / var_sd)
        out = {"known": known, "proj": mean, "sd": var_sd}
    else:
        known = float(win.max()) if len(win) else float("-inf")
        share_le = float((recent <= t).mean()) if len(recent) else 1.0
        p_above = 1.0 if known > t else 1 - share_le ** left
        out = {"known": known if len(win) else None, "proj": None, "sd": None}
    py = p_above if hi else 1 - p_above
    return {**out, "p_yes": py, "days": days, "days_known": int(len(win)), "left": left,
            "through": through, "mu": mu, "recent_sd": sd, "recent_max": float(recent.max()) if len(recent) else None}


def annotate(markets: pd.DataFrame, daily: pd.DataFrame | None) -> pd.DataFrame:
    df = markets.copy()
    for c in ("pw_line", "p_fav", "basis"):
        if c not in df:
            df[c] = None
    if daily is None or daily.empty or df.empty or "rules_primary" not in df:
        return df
    for i, m in df.iterrows():
        r = parse_rules(str(m.get("rules_primary") or ""))
        if not r:
            continue
        res = model(daily, r)
        if not res:
            continue
        thru = f"{res['through']:%b %-d}"
        if r["kind"] == "sum":
            basis = f"{res['known']:.0f} calls in {res['days_known']}/{res['days']} days, proj {res['proj']:.0f}" + \
                    (f" ± {res['sd']:.0f}" if res["sd"] else "")
            line = (f"PortWatch {r['chokepoint']}: {res['known']:.0f} transit calls over {res['days_known']} of "
                    f"{res['days']} days (data through {thru}), {res['left']} days to come at {res['mu']:.1f}/day "
                    f"(SD {res['recent_sd']:.1f}, last {RECENT_DAYS} days): projected {res['proj']:.0f}")
        else:
            top = "none yet" if res["known"] is None else f"{res['known']:.0f}"
            basis = f"top day so far {top} ({res['days_known']}/{res['days']} days), recent max {res['recent_max']:.0f}"
            line = (f"PortWatch {r['chokepoint']}: highest day so far {top} over {res['days_known']} of "
                    f"{res['days']} days (data through {thru}); last {RECENT_DAYS} days avg {res['mu']:.1f}, "
                    f"max {res['recent_max']:.0f}; {res['left']} days to come")
        pf = res["p_yes"] if m.get("fav_side") == "yes" else 1 - res["p_yes"]
        df.at[i, "p_fav"] = pf
        df.at[i, "basis"] = basis + f" (thru {thru})"
        pct = ">99.9" if pf > 0.999 else ("<0.1" if pf < 0.001 else f"{100 * pf:.1f}")
        df.at[i, "pw_line"] = line + f"; model: {str(m.get('fav_side')).upper()} wins {pct}%"
    return df


# ---- daily job ----

def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py portwatch")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--date")
    ap.add_argument("--explore", action="store_true", help="print the layer, chokepoint names and latest days")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    dt = a.date or today_ny(now)
    url = LAYER_URL
    if a.explore:
        meta = http.get(url, params={"f": "json"}, timeout=30).json()
        print(f"Layer {url}: {meta.get('name')}; fields: "
              + ", ".join(f"{f.get('name')}:{f.get('type', '')[13:]}" for f in meta.get("fields") or []))
        js = http.get(f"{url}/query", params={"where": "1=1", "outFields": "*", "resultRecordCount": 2,
                                              "orderByFields": "date DESC", "f": "json"}, timeout=60).json()
        print("sample:", [f.get("attributes") for f in js.get("features") or []] or js)
    daily = fetch(now - timedelta(days=LOOKBACK_DAYS), url=url)
    rel = store.partition("underlying/portwatch", dt, name="daily.parquet")
    store.write_parquet(daily, store.DATA / rel)
    if a.push:
        upload([rel])
    lines = [f"# IMF PortWatch {dt}", "", f"Layer: {url}",
             f"{len(daily):,} daily rows for {daily['portname'].nunique()} chokepoints, through "
             f"{daily['date'].max():%Y-%m-%d}." if len(daily) else "No rows returned."]
    if a.explore and len(daily):
        lines.append("Chokepoints: " + ", ".join(sorted(daily["portname"].dropna().unique())))
        for cp in ("Strait of Hormuz", "Suez Canal", "Panama Canal", "Bab el-Mandeb Strait"):
            s = _series(daily, cp).tail(10)
            lines.append(f"{cp}: " + ", ".join(f"{d:%m-%d} {n:.0f}" for d, n in zip(s["date"], s["n_total"])))
    print("\n".join(lines))
    return 0
