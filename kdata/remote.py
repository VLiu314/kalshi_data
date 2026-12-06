"""Sync data/ with the Cloudflare R2 bucket (S3 API). Adapted from investr_data/factor_db/fdb/remote.py.

    python -m kdata.remote pull     # bucket -> data/
    python -m kdata.remote push     # data/ -> bucket (only files whose MD5 differs from the object's ETag)
    python -m kdata.remote ls

Environment (GitHub Actions secrets, or your shell for local use):
    R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_ENDPOINT (https://<account_id>.r2.cloudflarestorage.com),
    R2_BUCKET (kalshi-data), optional R2_PREFIX (default: none, the bucket is dedicated to this repo).
"""
from __future__ import annotations

import hashlib
import logging
import os
import sys
from pathlib import Path

from . import store

log = logging.getLogger("remote")

ENV = ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ENDPOINT", "R2_BUCKET")


class NotConfigured(Exception):
    pass


def config() -> dict:
    vals = {k: (os.environ.get(k) or "").strip() for k in ENV}
    missing = [k for k, v in vals.items() if not v]
    if missing:
        raise NotConfigured(f"missing R2 settings: {', '.join(missing)} (add them as Actions repository secrets)")
    vals["R2_PREFIX"] = (os.environ.get("R2_PREFIX") or "").strip().strip("/")
    return vals


def client(cfg: dict):
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=cfg["R2_ENDPOINT"],
        aws_access_key_id=cfg["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=cfg["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
        config=Config(retries={"max_attempts": 5, "mode": "standard"}),
    )


def key(cfg: dict, rel: str) -> str:
    return f"{cfg['R2_PREFIX']}/{rel}" if cfg["R2_PREFIX"] else rel


def list_objects(s3, cfg: dict, under: str = "") -> dict[str, str]:
    """Relative key -> ETag (quotes stripped), for everything under the prefix (and `under`, if given)."""
    base = f"{cfg['R2_PREFIX']}/" if cfg["R2_PREFIX"] else ""
    out = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=cfg["R2_BUCKET"], Prefix=base + under):
        for o in page.get("Contents", []):
            out[o["Key"][len(base):]] = o["ETag"].strip('"')
    return out


def _md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _local_files(root: Path) -> dict[str, Path]:
    out = {}
    for p in root.rglob("*"):
        if p.is_file() and not p.name.startswith(".") and not p.name.endswith(".tmp"):
            out[p.relative_to(root).as_posix()] = p
    return out


def _ctype(rel: str) -> str:
    if rel.endswith(".json"):
        return "application/json"
    if rel.endswith(".csv"):
        return "text/csv"
    if rel.endswith(".md"):
        return "text/markdown"
    return "application/octet-stream"


def put_bytes(s3, cfg: dict, rel: str, body: bytes) -> None:
    s3.put_object(Bucket=cfg["R2_BUCKET"], Key=key(cfg, rel), Body=body, ContentType=_ctype(rel))


def get_bytes(s3, cfg: dict, rel: str) -> bytes:
    return s3.get_object(Bucket=cfg["R2_BUCKET"], Key=key(cfg, rel))["Body"].read()


def delete(s3, cfg: dict, rel: str) -> None:
    s3.delete_object(Bucket=cfg["R2_BUCKET"], Key=key(cfg, rel))


def pull(dest: Path | None = None, under: str = "", cfg: dict | None = None) -> int:
    dest = dest or store.DATA
    cfg = cfg or config()
    s3 = client(cfg)
    remote = list_objects(s3, cfg, under)
    n = 0
    for rel, etag in sorted(remote.items()):
        path = dest / rel
        if path.exists() and _md5(path) == etag:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        s3.download_file(cfg["R2_BUCKET"], key(cfg, rel), str(path))
        n += 1
    log.info("pulled %d of %d objects from r2://%s/%s", n, len(remote), cfg["R2_BUCKET"], cfg["R2_PREFIX"] + under)
    return n


def push(src: Path | None = None, cfg: dict | None = None) -> int:
    src = src or store.DATA
    cfg = cfg or config()
    s3 = client(cfg)
    remote = list_objects(s3, cfg)
    local = _local_files(src)
    n = 0
    for rel, path in sorted(local.items()):
        if remote.get(rel) == _md5(path):
            continue
        # single-part upload keeps ETag == MD5, which is what the diff above relies on
        with open(path, "rb") as f:
            s3.put_object(Bucket=cfg["R2_BUCKET"], Key=key(cfg, rel), Body=f, ContentType=_ctype(rel))
        n += 1
    log.info("pushed %d changed of %d local files to r2://%s/%s", n, len(local), cfg["R2_BUCKET"], cfg["R2_PREFIX"])
    return n


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cmd = (argv if argv is not None else sys.argv[1:] or ["ls"])[0]
    try:
        cfg = config()
    except NotConfigured as e:
        log.error("%s", e)
        return 2
    if cmd == "pull":
        pull(cfg=cfg)
    elif cmd == "push":
        push(cfg=cfg)
    elif cmd == "ls":
        for rel, etag in sorted(list_objects(client(cfg), cfg).items()):
            print(rel, etag)
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
