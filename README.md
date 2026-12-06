# kalshi_data

A read-only data feed for Kalshi prediction markets. It is built for one strategy: finding markets whose outcome is
already close to certain while an ask of 97c or more is still open. Data goes to Cloudflare R2 as date-partitioned
Parquet, and DuckDB queries it. Nothing here places orders, and Kalshi's public market data needs no API key.

It follows the conventions of `investr_data` (factor_db, 13f_tracker): a small package, an `update.py` entry point,
R2 sync with boto3, retry helpers, offline tests with recorded responses and a mocked S3, and GitHub Actions.

## Status

| PR | What | State |
| --- | --- | --- |
| 1 | Scaffold, Kalshi client, fees, R2 connection, CI and smoke test | this PR |
| 2 | Daily watchlist snapshot + orderbooks at 95c+, weekly discovery scan | planned |
| 3 | Settled markets and results, DuckDB views, checks, failure alerts | planned |
| 4 | Near-close watcher (hourly within 48h, every minute in the last hour) | planned |
| 5 | Underlying data per series (WTI, DOGE, YouTube views) | planned |

## Layout

```
kdata/
  client.py   public Kalshi REST client: cursor pagination, ~5 req/s throttle, dollar/_fp strings -> floats,
              orderbook helpers (books hold bids only: YES ask = 1 - best NO bid)
  http.py     GET with retry/backoff on 5xx, connection errors and 429 (honors Retry-After)
  fees.py     taker/maker fee formula from the fee schedule, rounded up to the cent per order
  store.py    paths and atomic Parquet/JSON writes; data/ mirrors the bucket layout
  remote.py   R2 pull/push/ls (only changed files move), plus small byte helpers
  smoke.py    live end-to-end check, reported as markdown
update.py     entry point: python update.py smoke [--r2] [--count]
tests/        pytest; fixtures are shaped after Kalshi's documented responses
```

## Setup

1. In Cloudflare R2, create a bucket named `kalshi-data`, then an API token with **Object Read & Write** limited to
   that bucket.
2. In this repo, under Settings > Secrets and variables > Actions, add `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`,
   `R2_ENDPOINT` (`https://<account_id>.r2.cloudflarestorage.com`, the same as investr_data) and `R2_BUCKET`
   (`kalshi-data`).
3. Run the **smoke** workflow from the Actions tab. Its summary shows the historical cutoff, a sample of open markets,
   an orderbook, the count of open markets, and whether the bucket round trip worked.

Local use takes the same four variables in your shell:

```
pip install -r requirements.txt
python update.py smoke --count          # Kalshi only
python update.py smoke --r2             # plus the bucket check
python -m kdata.remote ls
python -m pytest -q tests               # also needs: pip install pytest "moto[s3]"
```

## Kalshi API notes

- Base URL `https://api.elections.kalshi.com/trade-api/v2` serves every category, not just elections.
- `GET /markets` returns up to 1,000 per page and carries the best bid, best ask and size at the top of the book, so
  candidate screening needs no orderbook calls. It cannot filter by price.
- `GET /markets/orderbooks` takes up to 100 tickers. Books list bids only.
- Markets settled before `GET /historical/cutoff`'s `market_settled_ts` are only in `/historical/markets`.
- Authenticated traffic is metered in tokens (Basic: 200 read tokens/s, about 20 requests/s). Anonymous limits are not
  published, so the client throttles itself to 5 requests/s (`KALSHI_RPS`).
- Taker fee = round_up(0.07 x M x C x P x (1 - P)); 100 contracts at 97c pay $0.21, and 1 contract pays $0.01.
