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
    # known share = 67.1 / 104 = 0.645; rest of month at 20/31 x 104 + 11/31 x 100 (Sep-Nov average) = 102.58;
    # final = 67.1 + 0.355 x 102.58 = 103.5; SD = 0.355 x hypot(SD(monthly), (104 - 100) / 2)
    assert pr["known_share"] == pytest.approx(0.645, abs=1e-3)
    assert pr["rest_rate"] == pytest.approx(102.58, abs=0.01) and pr["recent"] == 100
    assert pr["final"] == pytest.approx(103.5, abs=0.01) and pr["days_known"] == 20 and pr["days"] == 31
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
    # far from the strike: the normal curve says >99.9%, the history floor caps the loss chance at 1.19%
    assert out.loc[0, "p_curve"] > 0.999 and out.loc[0, "p_fav"] == pytest.approx(1 - ca_tail("down", 3.5))
    assert out.loc[0, "cc_line"].startswith("Carbon Arc Best Buy Co (Big Box): 20/31 days in (data through 2026-12-20), "
                                            "month so far 67.1 index pts, rest of month at 102.6 YoY (this month so far "
                                            "104.0, last 3 months 100.0, weighted by days in), projected final 103.5")
    assert 0.6 < out.loc[1, "p_fav"] < 0.8   # NO > 104 with the final projected at 103.5
    assert "Big Box Array (2 companies, equal weight)" in out.loc[2, "cc_line"] and out.loc[2, "p_fav"] > 0.98


def ca_tail(direction, k):
    from kdata import tails
    return tails.observed(k, tails.CARD[direction])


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


RULES_NEW = ("If the Carbon Arc Prisms growth index for the credit card spend of Best Buy for the United States is "
             "above {k} index points at December 2026, the market resolves to Yes.")
SECONDARY_NEW = ("This market uses the first Growth value Carbon Arc publishes for Best Buy in the United States for "
                 "each specified completed month in the Historical view of the Big Box Credit Card Prism, rounded.")


def test_parse_new_wording_takes_prism_from_secondary():
    assert ca.parse_rules(RULES_NEW.format(k=97), SECONDARY_NEW) == {"kind": "prism", "entity": "Best Buy",
                                                                     "prism": "Big Box", "month": "2026-12"}
    assert ca.parse_rules(RULES_NEW.format(k=97))["prism"] is None


def test_entity_rows_matches_names_and_skips_foot_traffic():
    foot = {**CATALOG["prisms"][0], "prism_id": "f1", "title": "QSR Foot Traffic", "insight_label": "Foot Traffic",
            "data_through": "2026-12-30",
            "entities": [{**CATALOG["prisms"][0]["entities"][0], "entity_name": "McDonald's"}]}
    qsr = {**CATALOG["prisms"][0], "prism_id": "q1", "title": "QSR",
           "entities": [{**CATALOG["prisms"][0]["entities"][0], "entity_name": "McDonald's Corporation"}]}
    p = ca.prism_rows({"prisms": [foot, qsr] + CATALOG["prisms"]})
    assert set(ca.entity_rows(p, "Best Buy", "Big Box")["entity_name"]) == {"Best Buy Co"}
    assert set(ca.entity_rows(p, "Best Buy", None)["entity_name"]) == {"Best Buy Co"}
    mcd = ca.entity_rows(p, "McDonald's", None)
    assert set(mcd["entity_name"]) == {"McDonald's Corporation"} and set(mcd["prism"]) == {"QSR"}
    assert ca.entity_rows(p, "Walmart", None).empty


def first_print_rows(gap_bby=3.0):
    # Kalshi paid the November value less the revision since; Target's series has no settled month
    return pd.DataFrame([
        {"series_ticker": "KXBBYCC", "month": "2026-11", "kalshi": 100.0 - gap_bby, "settled_at": "2026-12-05",
         "kind": "prism", "entity": "Best Buy", "prism": "Big Box", "array": None},
        {"series_ticker": "KXBIGBOXARRAY", "month": "2026-11", "kalshi": 96.0, "settled_at": "2026-12-05",
         "kind": "array", "entity": None, "prism": None, "array": "Big Box"},
    ])


def test_restatement_cut_on_recent_level():
    p, a = ca.prism_rows(CATALOG), ca.array_rows(CATALOG)
    m = pd.DataFrame([{**market("KXBBYCC-05JAN27-T103", RULES_NEW.format(k=103), 103), "rules_secondary": SECONDARY_NEW},
                      market("KXBIGBOXARRAY-10JAN27-T99", RULES_ARR.format(k=99), 99),
                      {**market("KXTGTCC-05JAN27-T95", RULES_BBY.replace("Best Buy Co", "Target").format(k=95), 95)}])
    g = ca.gaps(first_print_rows(), p, a)
    assert list(g["gap"].round(2)) == [3.0, 4.0]          # Best Buy Co Nov 100 vs 97; array Nov 100 vs 96
    plain = ca.annotate(m, p, a)
    out = ca.annotate(m, p, a, first_print_rows())
    # Only the recent-months part of the rest-of-month rate is on the restated scale: Best Buy's Nov gap of 3.0
    # comes off it, weighted by (share of month left 0.355) x (share of days still to come 0.355) = 0.126
    adj = 67.1 + (1 - 67.1 / 104) * (20 / 31 * 104 + 11 / 31 * (100 - 3.0))
    assert f"projected final {adj:.1f} (1 recent months restated +3.0 vs Kalshi's payouts)" in out.loc[0, "cc_line"]
    assert "last 3 months 100.0 less 3.0 restatement" in out.loc[0, "cc_line"]
    assert out.loc[0, "basis"].startswith(f"proj {adj:.1f} ± ")
    assert out.loc[0, "p_fav"] < plain.loc[0, "p_fav"]
    assert "restated +4.0" in out.loc[1, "cc_line"]                          # the array's own Nov gap
    assert "median restatement +3.5 across series" in out.loc[2, "cc_line"]   # Target: no settled month of its own
    assert out.loc[2, "cc_days"] == 20


def test_card_spend_needs_min_days(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    p, a = ca.prism_rows(CATALOG), ca.array_rows(CATALOG)
    m = pd.DataFrame([market("KXBBYCC-05JAN27-T95", RULES_BBY.format(k=95), 95, ask=0.85)])
    now = datetime(2026, 12, 21, 10, 47, tzinfo=timezone.utc)
    r = {**screen.DEFAULT_RULES, "cc_min_days": 21}
    assert screen.card_spend(m, None, p, a, r, now).empty
    assert len(screen.card_spend(m, None, p, a, {**r, "cc_min_days": 20}, now)) == 1


def test_revisions_backtest():
    from kdata import revisions
    g = pd.DataFrame({"series_ticker": ["A", "A", "B"], "month": ["2026-10", "2026-11", "2026-11"],
                      "kalshi": [97.0, 100.0, 105.0], "carbon_arc": [104.0, 103.5, 108.0], "gap": [7.0, 3.5, 3.0]})
    bt = revisions.backtest(g)
    assert len(bt) == 1 and bt.iloc[0]["err_current"] == pytest.approx(-4.0) and bt.iloc[0]["err_adjusted"] == 3.0
    assert list(revisions.summary(g)["n"]) == [1, 2]


def test_revisions_rescore():
    from kdata import revisions
    bt = pd.DataFrame({"series_ticker": ["A"], "month": ["2026-11"], "err_adjusted": [6.0]})
    hist = {"A": pd.Series([98.0, 102.0, 100.0, 104.0], index=["2026-07", "2026-08", "2026-09", "2026-12"])}
    rs = revisions.rescore(bt, hist, 1.0)
    assert rs.iloc[0]["sd_month"] == pytest.approx(2.0) and rs.iloc[0]["z"] == pytest.approx(6 / 5 ** 0.5)


def test_early_month_dip_does_not_set_the_rest_of_month():
    """Dec 2026 case: 11 days in at ~80 YoY vs ~96 the last 3 months (Cyber Monday moved into November)."""
    ent = {"entity_id": 1, "entity_name": "Dick's Sporting Goods",
           "mtd_yoy": [{"date": f"2026-12-{d:02d}", "value": 79.5} for d in range(1, 12)],
           "hist_yoy": [{"month": f"2026-{mo:02d}", "value": v} for mo, v in
                        zip(range(1, 12), [94.1, 99.7, 94.1, 98.1, 96.9, 97.3, 93.9, 93.0, 99.0, 95.5, 94.4])]
           + [{"month": "2026-12", "value": 25.3}]}
    cat = {"prisms": [{**CATALOG["prisms"][0], "data_through": "2026-12-11", "title": "Athletic Wear",
                       "entities": [ent]}]}
    pr = ca.project(ca.prism_rows(cat), "2026-12")
    # rest at 11/31 x 79.5 + 20/31 x 96.3 = 90.3, not 79.5; the 16.8 gap widens the SD to about 6
    assert pr["rest_rate"] == pytest.approx(90.3, abs=0.05)
    assert pr["final"] == pytest.approx(25.3 + (1 - 25.3 / 79.5) * 90.3, abs=0.05)
    assert 5.5 < pr["sd"] < 6.5


def test_running_month_to_date_uses_latest_point():
    ent = {"entity_id": 1, "entity_name": "Chipotle",
           "mtd_yoy": [{"date": f"2026-12-{d:02d}", "value": v} for d, v in
                       zip(range(1, 6), [108.7, 106.1, 105.3, 103.0, 100.0])],
           "hist_yoy": [{"month": f"2026-{mo:02d}", "value": 100.0 + (mo % 2)} for mo in range(1, 12)]
           + [{"month": "2026-12", "value": 16.0}]}
    cat = {"prisms": [{**CATALOG["prisms"][0], "data_through": "2026-12-05", "title": "QSR", "entities": [ent]}]}
    pr = ca.project(ca.prism_rows(cat), "2026-12")
    assert pr["mtd_rate"] == 100.0 and pr["known_share"] == pytest.approx(0.16)
