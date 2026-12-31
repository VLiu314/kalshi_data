"""DuckDB over the Kalshi tables, read straight from R2 or from a local copy.

    from kdata import db
    con = db.connect()                 # reads r2://<bucket>/... (needs the R2_* variables)
    con = db.connect(local=True)       # pulls changed files into data/ first, then reads them locally
    con.execute("select \"group\", count(*) from markets where dt = (select max(dt) from markets) group by 1").df()

Views (missing tables are skipped with a warning):
    series      ref/series.parquet
    events      ref/events/dt=*/          (column dt)
    markets     snapshots/markets/dt=*/   (column dt)
    orderbooks  snapshots/orderbooks/dt=*/
    discovery   discovery/dt=*/
    settled     settled/markets/month=*/  (column month)
    underlying  underlying/bars/dt=*/     (each day's file repeats history: filter on the latest dt)
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import duckdb

from . import remote, store

log = logging.getLogger("db")

TABLES = {
    "series": "ref/series.parquet",
    "events": "ref/events/*/*.parquet",
    "markets": "snapshots/markets/*/*.parquet",
    "orderbooks": "snapshots/orderbooks/*/*.parquet",
    "discovery": "discovery/*/*.parquet",
    "settled": "settled/markets/*/*.parquet",
    "underlying": "underlying/bars/*/*.parquet",
    "rain_paper": "paper/rain/*/*.parquet",
}


def _account_id(endpoint: str) -> str:
    m = re.match(r"https?://([0-9a-f]+)\.r2\.cloudflarestorage\.com", endpoint.strip())
    if not m:
        raise ValueError(f"R2_ENDPOINT doesn't look like https://<account_id>.r2.cloudflarestorage.com: {endpoint}")
    return m.group(1)


def _view(con: duckdb.DuckDBPyConnection, name: str, pattern: str) -> bool:
    hive = "*" in pattern
    src = f"read_parquet('{pattern}', hive_partitioning={str(hive).lower()}, union_by_name=true)"
    try:
        con.execute(f"create or replace view {name} as select * from {src}")
        con.execute(f"select 1 from {name} limit 0")
        return True
    except duckdb.Error as e:
        log.warning("skipping view %s (%s)", name, str(e).splitlines()[0])
        con.execute(f"drop view if exists {name}")
        return False


def connect(local: bool = False, data_dir: Path | None = None, pull: bool = True) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    if local or data_dir is not None:
        root = Path(data_dir or store.DATA)
        if pull and data_dir is None:
            remote.pull(root)
        base = root.as_posix().rstrip("/")
    else:
        cfg = remote.config()
        con.execute("install httpfs; load httpfs;")
        q = lambda v: "'" + v.replace("'", "''") + "'"  # noqa: E731 (DDL takes no bound parameters)
        con.execute(f"create or replace secret r2 (type r2, key_id {q(cfg['R2_ACCESS_KEY_ID'])}, "
                    f"secret {q(cfg['R2_SECRET_ACCESS_KEY'])}, account_id {q(_account_id(cfg['R2_ENDPOINT']))})")
        base = f"r2://{cfg['R2_BUCKET']}" + (f"/{cfg['R2_PREFIX']}" if cfg["R2_PREFIX"] else "")
    for name, pattern in TABLES.items():
        _view(con, name, f"{base}/{pattern}")
    return con


def main(argv=None) -> int:
    """python update.py query "select ..." [--local]: run SQL against the views and print the result."""
    import argparse
    import sys

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py query")
    ap.add_argument("sql")
    ap.add_argument("--local", action="store_true", help="pull into data/ and read locally")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    con = connect(local=a.local)
    df = con.execute(a.sql).df()
    with __import__("pandas").option_context("display.max_rows", 200, "display.max_columns", 50, "display.width", 250):
        print("```\n" + df.to_string(index=False) + "\n```")
    return 0
