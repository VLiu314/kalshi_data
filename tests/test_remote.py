import pandas as pd
import pytest

from kdata import remote, store

moto = pytest.importorskip("moto")


@pytest.fixture
def cfg(monkeypatch):
    env = {"R2_ACCESS_KEY_ID": "k", "R2_SECRET_ACCESS_KEY": "s", "R2_ENDPOINT": "https://s3.us-east-1.amazonaws.com",
           "R2_BUCKET": "kalshi-data"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("R2_PREFIX", raising=False)
    with moto.mock_aws():
        c = remote.config()
        s3 = remote.client(c)
        s3.create_bucket(Bucket="kalshi-data")
        yield c


def test_config_reports_missing(monkeypatch):
    for k in remote.ENV:
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(remote.NotConfigured, match="R2_BUCKET"):
        remote.config()


def test_push_pull_roundtrip_skips_unchanged(cfg, tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest"
    df = pd.DataFrame({"ticker": ["A", "B"], "yes_ask_dollars": [0.97, 0.98]})
    store.write_parquet(df, src / store.partition("snapshots/markets", "2026-12-06"))
    store.write_json({"ok": True}, src / "state" / "run.json")
    assert remote.push(src, cfg=cfg) == 2
    assert remote.push(src, cfg=cfg) == 0  # nothing changed
    assert remote.pull(dest, cfg=cfg) == 2
    assert remote.pull(dest, cfg=cfg) == 0
    back = pd.read_parquet(dest / "snapshots/markets/dt=2026-12-06/part.parquet")
    pd.testing.assert_frame_equal(back, df)


def test_prefix_and_bytes_helpers(cfg, monkeypatch):
    monkeypatch.setenv("R2_PREFIX", "/kalshi/")
    c = remote.config()
    s3 = remote.client(c)
    remote.put_bytes(s3, c, "state/smoke/x.txt", b"hi")
    assert s3.list_objects_v2(Bucket="kalshi-data")["Contents"][0]["Key"] == "kalshi/state/smoke/x.txt"
    assert remote.list_objects(s3, c) == {"state/smoke/x.txt": remote.list_objects(s3, c)["state/smoke/x.txt"]}
    assert remote.get_bytes(s3, c, "state/smoke/x.txt") == b"hi"
    remote.delete(s3, c, "state/smoke/x.txt")
    assert remote.list_objects(s3, c) == {}
