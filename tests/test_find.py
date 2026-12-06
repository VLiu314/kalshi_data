from kdata import find
from kdata.client import Client


class Resp:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


SERIES = [{"ticker": "KXDOGEMIN", "title": "How low will DOGE get?", "category": "Crypto", "tags": ["Dogecoin"]},
          {"ticker": "KXWTIMAX", "title": "WTI oil monthly high", "category": "Commodities", "tags": []}]


def fake_get(url, params=None):
    if url.endswith("/series"):
        return Resp({"series": SERIES, "cursor": ""})
    return Resp({"markets": [{"ticker": params["series_ticker"] + "-X", "title": "example"}], "cursor": ""})


def test_find_matches_title_and_tags(monkeypatch, capsys):
    monkeypatch.setattr(find, "Client", lambda: Client(base_url="https://x/v2", rps=1000, get=fake_get, sleep=lambda s: None))
    assert find.main(["--query", 'dogecoin "oil monthly"']) == 0
    out = capsys.readouterr().out
    assert "## `dogecoin`: 1 series" in out and "KXDOGEMIN" in out
    assert "## `oil monthly`: 1 series" in out and "| KXWTIMAX |" in out
