from datetime import datetime, timezone

import pandas as pd
import pytest

from kdata import carbonarc as ca, screen, store, watchlist

RULES_BBY = ("If the Carbon Arc Prisms growth index for the credit card spend of Best Buy Co in the “Big Box” Prism "
             "for the United States is above {k} index points at December 2026, the market resolves to Yes.")
RULES_ARR = "If the value of the Carbon Arc Big Box Array is above {k} index points at the December 2026 close, the market resolves to Yes."


def test_parse_rules():
    assert ca.parse_rules(RULES_BBY.format(k=97)) == {"kind": "prism", "entity": "Best Buy Co", "prism": "Big Box",
                                                       "month": "2026-12"}
    assert ca.parse_rules(RULES_ARR.format(k=99.5)) == {"kind": "array", "array": "Big Box", "month": "2026-12"}
    assert ca.parse_rules("If the percentage change in Carbon Arc Amazon Credit Card Spend for Cyber Monday 2026") is None


CATALOG = {
    "prisms": [{"prism_id": "p1", "title": "Big Box", "category": "Credit Card", "insight_label": "Credit Card Spend",
                "data_through": "2026-12-20",
                "entities": [{"entity_id": 1, "entity_name": name,
                              "mtd_yoy": [{"date": f"2026-12-{d:02d}", "value": level} for d in range(1, 21)],
                              "hist_yoy": [{"month": f"2026-{mo:02d}", "value": v} for mo, v in
                                           zip(range(1, 12), [98, 102, 100, 99, 101, 103, 97, 100, 102, 98, 100])]
                              + [{"month": "2026-12", "value": partial}]}
                             for name, level, partial in (("Best Buy Co", 104.0, 67.1), ("Target", 96.0, 61.9))]}],
    "arrays": [{"array_id": "a1", "title": "Big Box", "source_prism_id": "p1", "data_through": "2026-11-30",
                "level": [{"month": "2026-11", "value": 100.0}]}],
}


def test_rows_and_projection():
    p, a = ca.prism_rows(CATALOG), ca.array_rows(CATALOG)
    assert len(a) == 1 and set(p["series"]) == {"mtd_yoy", "hist_yoy"}
    pr = ca.project(p[p["entity_name"] == "Best Buy Co"], "2026-12")
    # known share = 67.1 / 104 = 0.645; final = 67.1 + 0.355 x 104 = 104.0; SD = 0.355 x SD(monthly)
    assert pr["known_share"] == pytest.approx(0.645, abs=1e-3)
    assert pr["final"] == pytest.approx(104.0, abs=0.01) and pr["days_known"] == 20 and pr["days"] == 31
    assert 0.3 < pr["sd"] < 1.0


def market(ticker, rules, k, side="yes", ask=0.97, size=500):
    return {"ticker": ticker, "group": "Credit card spend", "series_ticker": ticker.split("-")[0], "title": ticker,
            "rules_primary": rules, "strike_type": "greater", "floor_strike": k, "fav_side": side, "fav_ask": ask,
            "fav_ask_size": size, "close_time": "2027-01-05T04:59:00Z"}


def test_annotate_prism_and_array():
    stale = {**CATALOG["prisms"][0], "prism_id": "p0", "data_through": "2026-11-30"}   # same title, older cut
    p, a = ca.prism_rows({"prisms": [stale] + CATALOG["prisms"]}), ca.array_rows(CATALOG)
    m = pd.DataFrame([market("KXBBYCC-05JAN27-T100", RULES_BBY.format(k=100), 100),
                      market("KXBBYCC-05JAN27-T104", RULES_BBY.format(k=104), 104, side="no", ask=0.6),
                      market("KXBIGBOXARRAY-10JAN27-T95", RULES_ARR.format(k=95), 95)])
    out = ca.annotate(m, p, a)
    assert out.loc[0, "p_fav"] > 0.999
    assert out.loc[0, "cc_line"].startswith("Carbon Arc Best Buy Co (Big Box): 20/31 days in (data through 2026-12-20), "
                                            "month so far 67.1 index pts, projected final 104.0")
    assert 0.4 < out.loc[1, "p_fav"] < 0.6
    assert "Big Box Array (2 companies, equal weight)" in out.loc[2, "cc_line"] and out.loc[2, "p_fav"] > 0.999


def test_card_spend_section_ranks_by_edge(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    wl = tmp_path / "wl.toml"
    wl.write_text('[[group]]\nname = "Card"\ntitle_contains = ["card"]\n')
    monkeypatch.setattr(watchlist, "PATH", wl)
    p, a = ca.prism_rows(CATALOG), ca.array_rows(CATALOG)
    m = pd.DataFrame([market("KXBBYCC-05JAN27-T100", RULES_BBY.format(k=100), 100, ask=0.97),
                      market("KXBBYCC-05JAN27-T95", RULES_BBY.format(k=95), 95, ask=0.85),
                      market("KXBBYCC-05JAN27-T103", RULES_BBY.format(k=103), 103, ask=0.90),   # model too low
                      market("KXBBYCC-05JAN27-T90", RULES_BBY.format(k=90), 90, ask=0.99, size=5)])  # too thin
    now = datetime(2026, 12, 21, 10, 47, tzinfo=timezone.utc)
    cc = screen.card_spend(m, None, p, a, screen.rules(), now)
    assert list(cc["ticker"]) == ["KXBBYCC-05JAN27-T95", "KXBBYCC-05JAN27-T100"]
    body = "\n".join(screen.table(cc))
    assert "closes Mon 23:59 ET, in 14.8 days" in body and "model: YES wins >99.9% before revisions" in body
