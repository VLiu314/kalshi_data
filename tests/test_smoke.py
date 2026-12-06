import json
from pathlib import Path

from kdata import smoke
from kdata.client import Client

FIX = Path(__file__).parent / "fixtures"


class Resp:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


def fake_get(url, params=None):
    if url.endswith("historical/cutoff"):
        return Resp({"market_settled_ts": 1767225600, "trades_created_ts": "2026-10-01T00:00:00Z"})
    if url.endswith("/markets"):
        page = "markets_page2.json" if (params or {}).get("cursor") else "markets_page1.json"
        return Resp(json.loads((FIX / page).read_text()))
    if url.endswith("/orderbook"):
        return Resp(json.loads((FIX / "orderbook.json").read_text()))
    if url.endswith("markets/orderbooks"):
        return Resp({"orderbooks": [{}]})
    raise AssertionError(url)


def test_smoke_report_without_r2(monkeypatch, capsys):
    monkeypatch.setattr(smoke, "Client", lambda: Client(base_url="https://x/v2", rps=1000, get=fake_get, sleep=lambda s: None))
    assert smoke.main(["--count"]) == 0
    out = capsys.readouterr().out
    assert "market_settled_ts" in out and "2026-01-01 00:00 UTC" in out
    assert "KXWTIMAX-26DEC31-T70" in out
    assert "2 open markets in 2 series; 2 with a side asking 97-99c with size behind it" in out


def test_smoke_r2_missing_secrets_fails(monkeypatch, capsys):
    monkeypatch.setattr(smoke, "Client", lambda: Client(base_url="https://x/v2", rps=1000, get=fake_get, sleep=lambda s: None))
    for k in ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ENDPOINT", "R2_BUCKET"):
        monkeypatch.delenv(k, raising=False)
    assert smoke.main(["--r2"]) == 1
    assert "Skipped: missing R2 settings" in capsys.readouterr().out


def test_favorite_ask_ignores_one_dollar_asks_and_empty_size():
    assert smoke.favorite_ask({"yes_ask_dollars": 0.97, "yes_ask_size_fp": 40}) == 0.97
    assert smoke.favorite_ask({"yes_ask_dollars": 0.97, "yes_ask_size_fp": 0}) is None
    assert smoke.favorite_ask({"no_ask_dollars": 1.0, "yes_bid_size_fp": 0}) is None
    assert smoke.favorite_ask({"yes_ask_dollars": 0.5, "yes_ask_size_fp": 9, "no_ask_dollars": 0.98,
                               "yes_bid_size_fp": 5}) == 0.98
