import pandas as pd
import pytest

from kdata import alert, db, settled, store, validate
from kdata.client import Client


class Resp:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


def sm(ticker, result, prev_ask, prev_bid, settled_ts="2026-11-30T23:00:00Z"):
    return {"ticker": ticker, "event_ticker": ticker.rsplit("-", 1)[0], "result": result,
            "previous_yes_ask_dollars": f"{prev_ask:.4f}", "previous_yes_bid_dollars": f"{prev_bid:.4f}",
            "settlement_ts": settled_ts, "close_time": settled_ts}


HIST = {"KXWTIMAX": [sm("KXWTIMAX-25DEC-T80", "no", 0.02, 0.01, "2025-12-31T20:00:00Z"),
                     sm("KXWTIMAX-26NOV-T70", "no", 0.05, 0.04)]}       # also in live: live copy wins
LIVE = {"KXWTIMAX": [sm("KXWTIMAX-26NOV-T70", "yes", 0.02, 0.01),        # NO was 0.99 favorite and lost
                     sm("KXWTIMAX-26NOV-T60", "yes", 0.98, 0.97)]}       # YES 0.98 favorite, won


def fake_get(url, params=None):
    if url.endswith("historical/markets"):
        return Resp({"markets": HIST.get(params["series_ticker"], []), "cursor": ""})
    if url.endswith("/markets") and params.get("status") == "settled":
        return Resp({"markets": LIVE.get(params["series_ticker"], []), "cursor": ""})
    raise AssertionError(url)


def test_prev_favorite_and_won():
    assert settled.prev_favorite({"previous_yes_ask_dollars": 0.02, "previous_yes_bid_dollars": 0.01}) == ("no", 0.99)
    assert settled.prev_favorite({"previous_yes_ask_dollars": 0.98, "previous_yes_bid_dollars": 0.97}) == ("yes", 0.98)
    assert settled.prev_favorite({"previous_yes_ask_dollars": None, "previous_yes_bid_dollars": 0}) == (None, None)
    assert settled.won("no", "yes") is False and settled.won("yes", "yes") is True and settled.won("yes", "") is None


def test_settled_pull_dedupes_and_partitions_by_month(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    c = Client(base_url="https://x/v2", rps=1000, get=fake_get, sleep=lambda s: None)
    df = settled.pull(c, {"KXWTIMAX": "WTI"})
    assert sorted(df["ticker"]) == ["KXWTIMAX-25DEC-T80", "KXWTIMAX-26NOV-T60", "KXWTIMAX-26NOV-T70"]
    t70 = df.set_index("ticker").loc["KXWTIMAX-26NOV-T70"]
    assert (t70["source"], t70["result"], t70["prev_fav_side"], t70["prev_fav_won"]) == ("live", "yes", "no", False)
    written = settled.write(df)
    assert sorted(written) == ["settled/markets/month=2025-12/part.parquet", "settled/markets/month=2026-11/part.parquet"]
    text = "\n".join(settled.summary(df, c.calls))
    assert "3 settled markets" in text
    assert "3 markets had a side asking 97-99c on their last full day; 1 of those lost (33.3%)" in text
    assert "| KXWTIMAX-26NOV-T70 | no | 0.99 | yes |" in text


def test_db_local_views(tmp_path):
    store.write_parquet(pd.DataFrame({"ticker": ["A", "B"], "fav_ask": [0.97, 0.5]}),
                        tmp_path / "snapshots/markets/dt=2026-12-05/part.parquet")
    store.write_parquet(pd.DataFrame({"ticker": ["A"], "fav_ask": [0.98], "new_col": [1]}),
                        tmp_path / "snapshots/markets/dt=2026-12-06/part.parquet")
    store.write_parquet(pd.DataFrame({"ticker": ["KXA"], "title": ["x"]}), tmp_path / "ref/series.parquet")
    con = db.connect(data_dir=tmp_path)
    assert con.execute("select count(*) from markets").fetchone()[0] == 3
    assert con.execute("select max(dt)::varchar from markets").fetchone()[0] == "2026-12-06"
    assert con.execute("select count(new_col) from markets").fetchone()[0] == 1   # union_by_name
    assert con.execute("select count(*) from series").fetchone()[0] == 1
    views = {r[0] for r in con.execute("select view_name from duckdb_views() where not internal").fetchall()}
    assert {"markets", "series"} <= views and "settled" not in views          # no files yet -> skipped


def test_account_id_from_endpoint():
    assert db._account_id("https://abc123.r2.cloudflarestorage.com") == "abc123"
    with pytest.raises(ValueError):
        db._account_id("https://example.com")


def test_check_snapshot_flags_problems():
    m = pd.DataFrame({"ticker": ["A", "A", "B"], "yes_ask_dollars": [0.5, 0.5, 1.2], "fav_ask": [0.97, 0.97, None]})
    books = pd.DataFrame({"ticker": []})
    p = validate.check_snapshot(m, books, ["A", "B"], prev_markets=10)
    assert any("duplicate tickers: A" in x for x in p)
    assert any("yes_ask_dollars outside 0-1" in x for x in p)
    assert any("orderbooks missing for 2 of 2" in x for x in p)
    assert any("fell from 10 to 3" in x for x in p)
    ok = pd.DataFrame({"ticker": ["A"], "yes_ask_dollars": [0.97], "fav_ask": [0.97]})
    assert validate.check_snapshot(ok, pd.DataFrame({"ticker": ["A"]}), ["A"], prev_markets=1) == []


def test_alert_skips_without_config_and_sends_with_it(monkeypatch):
    for k in alert.REQUIRED:
        monkeypatch.delenv(k, raising=False)
    assert alert.send(alert.compose("s", "b")) is False
    sent = []

    class FakeSMTP:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context=None):
            pass

        def login(self, u, p):
            sent.append(("login", u))

        def send_message(self, msg):
            sent.append(("to", msg["To"]))

    class Mod:
        SMTP = FakeSMTP
        SMTP_SSL = FakeSMTP

    for k, v in {"SMTP_HOST": "h", "SMTP_USER": "u", "SMTP_PASSWORD": "p", "EMAIL_TO": "a@x, b@x"}.items():
        monkeypatch.setenv(k, v)
    assert alert.send(alert.compose("s", "b"), smtp=Mod) is True
    assert sent == [("login", "u"), ("to", "a@x, b@x")]
