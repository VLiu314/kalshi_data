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
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
