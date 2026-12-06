from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from kdata import alert, store, watch, watchlist
from kdata.client import Client

T0 = datetime(2026, 12, 31, 22, 0, tzinfo=timezone.utc)   # 5:00 pm ET on Dec 31


def mk(ticker, yes_ask, size, close):
    return {"ticker": ticker, "event_ticker": ticker.rsplit("-", 1)[0], "yes_ask_dollars": f"{yes_ask:.4f}",
            "yes_ask_size_fp": f"{size:.2f}", "yes_bid_dollars": f"{yes_ask - 0.02:.4f}", "yes_bid_size_fp": "1.00",
            "no_ask_dollars": f"{1 - yes_ask + 0.02:.4f}", "close_time": close.strftime("%Y-%m-%dT%H:%M:%SZ")}


class Resp:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class FakeKalshi:
    """DOGE market closes 30 min after T0; WTI market closes in 20 h; ask on DOGE rises to 0.98 on the 2nd poll."""

    def __init__(self):
        self.polls = 0
        self.params = []

    def __call__(self, url, params=None):
        params = params or {}
        self.params.append((url, params))
        if url.endswith("/series"):
            return Resp({"series": [{"ticker": "KXDOGEMAXMON", "title": "Doge"}, {"ticker": "KXWTIMAX", "title": "WTI"}],
                         "cursor": ""})
        if url.endswith("/markets") and "tickers" in params:
            self.polls += 1
            ask = 0.96 if self.polls == 1 else 0.98
            return Resp({"markets": [mk("KXDOGEMAXMON-26DEC31-012", ask, 50, T0 + timedelta(minutes=30))], "cursor": ""})
        if url.endswith("/markets"):
            assert "status" not in params and params["min_close_ts"] == int(T0.timestamp())
            rows = {"KXDOGEMAXMON": [mk("KXDOGEMAXMON-26DEC31-012", 0.95, 50, T0 + timedelta(minutes=30))],
                    "KXWTIMAX": [mk("KXWTIMAX-26DEC31-T70", 0.97, 25, T0 + timedelta(hours=20))]}[params["series_ticker"]]
            return Resp({"markets": rows, "cursor": ""})
        raise AssertionError(url)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    wl = tmp_path / "wl.toml"
    wl.write_text('[[group]]\nname = "DOGE"\nseries = ["KXDOGEMAXMON"]\n[[group]]\nname = "WTI"\nseries = ["KXWTIMAX"]\n'
                  '[rules]\nmin_contracts = 20\n')
    monkeypatch.setattr(watchlist, "PATH", wl)
    sent = []
    monkeypatch.setattr(alert, "send", lambda msg: sent.append(msg.get_content()) or True)
    monkeypatch.setenv("NTFY_TOPIC", "")
    return sent


def test_rules_merge_defaults(env):
    r = watch.rules()
    assert r["min_contracts"] == 20 and r["ask_min"] == 0.97


def test_hourly_alert_then_minute_polls_until_close(env):
    fake = FakeKalshi()
    c = Client(base_url="https://x/v2", rps=1000, get=fake, sleep=lambda s: None)
    now = [T0]

    def clock():
        return now[0]

    def sleep(s):
        now[0] += timedelta(seconds=s)

    df, written, lines = watch.run(c, minutes=60, interval=600, push=False, clock=clock, sleep=sleep)
    # hourly check: WTI at 0.97 with 25 contracts alerts; DOGE at 0.95 doesn't
    # polls at +10, +20 (DOGE rises to 0.98 -> alert); +30 is the DOGE close, loop ends at close + 1 min
    assert fake.polls == 3
    assert len(env) == 2
    assert "KXWTIMAX-26DEC31-T70: buy YES at 0.97, 25 contracts" in env[0]
    assert "KXDOGEMAXMON-26DEC31-012: buy YES at 0.98" in env[1]
    assert set(df["kind"]) == {"hourly", "minute"}
    assert written[0].startswith("intraday/dt=2026-12-31/run-220000")
    sent = store.read_json(store.DATA / "state/watch/alerted-2026-12-31.json")
    assert sent == ["KXDOGEMAXMON-26DEC31-012", "KXWTIMAX-26DEC31-T70"]
    assert "Polling 1 markets every 600s" in "\n".join(lines)


def test_no_repeat_alerts_same_day(env):
    store.write_json(["KXWTIMAX-26DEC31-T70"], store.DATA / "state/watch/alerted-2026-12-31.json")
    c = Client(base_url="https://x/v2", rps=1000, get=FakeKalshi(), sleep=lambda s: None)
    now = [T0]
    watch.run(c, minutes=60, interval=600, push=False, clock=lambda: now[0],
              sleep=lambda s: now.__setitem__(0, now[0] + timedelta(seconds=s)))
    assert len(env) == 1 and "KXDOGEMAXMON" in env[0]


def test_ntfy_push(monkeypatch):
    calls = []
    monkeypatch.setenv("NTFY_TOPIC", "my-topic")
    assert watch.push_ntfy("t", "b", post=lambda url, **k: calls.append((url, k["headers"]["Title"]))) is True
    assert calls == [("https://ntfy.sh/my-topic", "t")]
    monkeypatch.setenv("NTFY_TOPIC", "")
    assert watch.push_ntfy("t", "b", post=lambda *a, **k: None) is False
