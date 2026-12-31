# kalshi_data

A read-only data feed for Kalshi prediction markets. It is built for one strategy: finding markets whose outcome is
already close to certain while an ask of 97c or more is still open. Data goes to Cloudflare R2 as date-partitioned
Parquet, and DuckDB queries it. Nothing here places orders, and Kalshi's public market data needs no API key.

It follows the conventions of `investr_data` (factor_db, 13f_tracker): a small package, an `update.py` entry point,
R2 sync with boto3, retry helpers, offline tests with recorded responses and a mocked S3, and GitHub Actions.

## Status

| PR | What | State |
| --- | --- | --- |
| 1 | Scaffold, Kalshi client, fees, R2 connection, CI and smoke test | merged |
| 2 | Daily watchlist snapshot + orderbooks at 95c+, weekly discovery scan | merged |
| 3 | Settled markets and results, DuckDB views, checks, failure alerts | merged |
| 4 | Morning screen email: watchlist markets at 97c+ with liquidity, closing within 48h | merged |
| 5 | Underlying prices (DOGE, WTI) with strike distance and model odds in the screen | merged |
| 6 | YouTube views: exact daily views from Kalshi settles + official-channel proxy (YouTube Data API) | merged |
| 7 | YouTube: artists' own channels, not '- Topic' | merged |
| 8 | Credit card spend: Carbon Arc month-to-date projection per market, ranked by edge; $10 minimum profit | merged |
| 9 | Carbon Arc match report | merged |
| 10 | Morning email as tables with Kalshi links and a "How to read this" section (`email_notes.md`) | merged |
| 11-15 | History floors (`calibrate`, `tails.py`), crypto + daily scan, Lose % columns, card spend revision haircut | merged |
| 16 | `update.py ranges`: NBA/NFL backtest of wide "range" bets (how often a game lands outside 100-360) | this PR |

## Layout

```
kdata/
  client.py   public Kalshi REST client: cursor pagination, ~5 req/s throttle, dollar/_fp strings -> floats,
              orderbook helpers (books hold bids only: YES ask = 1 - best NO bid)
  http.py     GET with retry/backoff on 5xx, connection errors and 429 (honors Retry-After)
  fees.py     taker/maker fee formula from the fee schedule, rounded up to the cent per order
  store.py    paths and atomic Parquet/JSON writes; data/ mirrors the bucket layout
  remote.py   R2 pull/push/ls (only changed files move), plus small byte helpers
  markets.py  market/orderbook objects -> flat rows; favorite side, ask and size at the ask
  watchlist.py  loads watchlist.toml (series tickers and/or title patterns)
  snapshot.py daily watchlist snapshot and weekly discovery scan
  settled.py  settled markets and results for the watchlist series (weekly)
  db.py       DuckDB views over every table, from R2 or a local copy; `update.py query`
  validate.py snapshot checks (empty, duplicates, prices outside 0-1, missing books, big drops)
  alert.py    SMTP email alerts (same settings as investr_data's 13f_tracker)
  underlying.py DOGE (Coinbase) and WTI (Kalshi's own settled KXWTI values) prices; strike distance model
  youtube.py  artist daily views: Kalshi's settled YouTube markets (exact) + YouTube Data API channel views (proxy)
  carbonarc.py Carbon Arc Prisms (what the card spend markets settle on): daily pull + month-end projection
  report.py   renders the screen as HTML/plain-text tables; notes come from email_notes.md
  screen.py   morning screen: email / phone push of the markets to watch today, with orderbook depth
  ranges.py   NBA/NFL history for wide range bets: miss rate, 95% upper bound, normal and t fits, break-even
  find.py     keyword search over Kalshi's series, to grow the watchlist
  smoke.py    live end-to-end check, reported as markdown
watchlist.toml  the series pulled every day
update.py     entry point: snapshot | discover | settled | underlying | youtube | carbonarc | rain | screen | query | find | smoke
cloudflare/dispatch_worker.js  starts the daily workflow on time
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

## Daily data

`.github/workflows/daily.yml` runs at 10:47 UTC (5:47 am ET in winter). It writes, in the bucket:

| Path | One row per |
| --- | --- |
| `ref/series.parquet` | Kalshi series (category, frequency, fee type and multiplier, settlement sources) |
| `ref/events/dt=YYYY-MM-DD/part.parquet` | open event in a watchlist series |
| `snapshots/markets/dt=YYYY-MM-DD/part.parquet` | open market in a watchlist series: every API field, plus `group`, `fav_side`, `fav_ask`, `fav_ask_size`, `snapshot_ts` |
| `snapshots/orderbooks/dt=YYYY-MM-DD/part.parquet` | price level of a market whose favorite side asks 95c+: `ticker`, `side` (of the bid), `price`, `contracts`, `rank` |
| `discovery/dt=YYYY-MM-DD/part.parquet` | (Mondays) market outside the watchlist, not a combo or sports, asking 97-99c with size |
| `settled/markets/month=YYYY-MM/part.parquet` | (Mondays) settled market in a watchlist series, with `result` and `settled_at` |
| `state/runs/*.json` | run log: files written, API calls, market count, check problems |

`dt` is the New York date. The favorite side is the side with the higher tradable ask; an ask of 1.00 only means
nobody bids the other side, so it is ignored. Size at the NO ask is the size of the best YES bid.

To add series, edit `watchlist.toml`. To find tickers, run the **smoke** workflow with `run` set to e.g.
`find doge "view count"`. For on-time starts, set up `cloudflare/dispatch_worker.js` (steps in the file).

## Morning screen

Right after the daily snapshot (~5:47 am ET), `update.py screen` sends one message listing the watchlist markets
that meet the `[rules]` in `watchlist.toml` (default: favorite side asking 0.97-0.99, at least 10 contracts at
that ask, closing within 48 hours), soonest close first. Each line shows the size at the best ask, the contracts
offered from 0.97 up to 0.99 in the orderbook, what they cost and what they pay after taker fees if the market
settles your way. For DOGE and WTI markets it adds a line like
`WTI 83.27 now; strike 86.99 is 1.6 SD away over 1.0 days; model: NO wins 94.0%` (see Underlying prices below).
On Mondays it adds the discovery scan's markets outside the watchlist. It is sent every day,
also when nothing qualifies, so a missing message means the run broke. It goes to whichever is set up:

- **Email:** the `SMTP_*` / `EMAIL_TO` secrets below.
- **Phone push:** install the ntfy app, subscribe to a hard-to-guess topic name, and add it as the `NTFY_TOPIC`
  secret. ntfy.sh topics are public to anyone who knows the name, so make it long and random.

Resend or preview: run the **daily** workflow with command `screen` (and `force` to resend), or the **smoke**
workflow with `run` set to `screen --push --dry-run`.

## Underlying prices

`update.py underlying` runs just before the screen and writes `underlying/bars/dt=YYYY-MM-DD/part.parquet`:

- **DOGE:** Coinbase DOGE-USD candles, hourly for 35 days and daily for 400. Kalshi settles on CF Benchmarks'
  DOGE index (per-minute values with the top and bottom 20% trimmed); Coinbase feeds that index, and its raw
  hourly high/low runs a little wider than it.
- **WTI:** the ICE front-month settles themselves, read from Kalshi's settled KXWTI markets (`expiration_value`,
  one per trading day, about two months back), plus today's level implied from the next KXWTI event (the strike
  where the YES mid crosses 50c). Yahoo CL=F is the fallback; Yahoo, Stooq and FRED all refuse GitHub's servers
  most of the time.

The model is deliberately simple: lognormal with no drift and 60-day daily volatility; for "ever above/below"
markets (monthly/annual highs and lows) it uses the high/low since the market opened and the reflection
principle (chance of touching = 2 x chance of ending past the strike). WTI max/min count trading-day settles
only. Treat it as a sanity check on the 97c+ price, not as a price.

## YouTube views

Kalshi settles the KXYTVIEWS* markets on each artist's global daily views on YouTube Charts, which no official
API exposes. `update.py youtube` (daily, before the screen) combines:

- **Exact history from Kalshi:** settled KXYTVIEWSD markets carry the artist's daily views for that day, and
  settled KXYTVIEWSW markets carry the week's highest daily views (`expiration_value`). Saved to
  `underlying/youtube/dt=YYYY-MM-DD/history.parquet`.
- **A proxy for the current trend:** the artist's official channel's total views from the YouTube Data API v3,
  once a day (`channels.list`, 1 quota unit per 50 channels; the free quota is 10,000 a day). The day-to-day
  change is the channel's daily views. It is not the settled number (Charts also counts other uploads of the
  artist's music), and the screen says so. Needs the `YOUTUBE_API_KEY` secret: in Google Cloud Console enable
  "YouTube Data API v3", create an API key restricted to it, and add it to the repo secrets. Channels are found
  by search the first time an artist appears (100 units each), cached in `state/youtube/channels.json`; pin a
  wrong match under `[youtube.channels]` in `watchlist.toml`. Totals accumulate in
  `state/youtube/channel_views.parquet`.

The screen line reads like `Bad Bunny: avg 27.1M daily views (SD 2.1M, 23 days of Kalshi settles); strike 33.0M
is 2.8 SD above; recent weekly highs ...; model: NO wins 99.4%`. The model treats daily views as normal (last
60 settled days); "at any point during" markets use the chance that any of the days left beats the strike.
Artists with only weekly markets are modeled from their past weekly highs.

## Credit card spend (Carbon Arc)

Kalshi's card spend markets settle on Carbon Arc Prisms: a company's year-over-year spend index for the month
(100 = same as last year). `update.py carbonarc` (daily, before the screen) reads the whole live catalog in one
call to `https://api.carbonarc.co/v2/public-prisms`, which needs no key (a `CARBONARC_API_TOKEN` secret is used
if present), and saves it under `underlying/carbonarc/dt=YYYY-MM-DD/`. Keeping a copy every day also records
Carbon Arc's revisions, so their size can be measured later.

For an unfinished month, a prism's `hist_yoy` value is cumulative (this month's spend so far over all of last
year's month), and each `mtd_yoy` point is one day's YoY. The projection is: final = month-so-far + (share of the
month still to come) x (average daily YoY so far), with an SD of (share to come) x (SD of the last 12 monthly
values). Late in the month the share to come is small, so the final value is nearly fixed: the edge described
in the strategy notes. Arrays are the equal-weight average of their prism's companies. Revisions are not in the
model.

The screen's **CREDIT CARD SPEND** section lists card spend markets, any close date, whose favorite asks 0.80-0.99,
where the model gives the favorite at least 95% (`cc_min_model`) and the contracts up to 0.99 pay at least $10
after fees (`min_profit`), biggest edge (model minus ask) first. `min_profit` also applies to the main watchlist
section, which drops the thin markets that only paid a few dollars.

## Monthly rain paper run (`update.py rain`)

On days 1-21 of each month the daily workflow logs three models' odds against every open monthly rain market it can
model, with the bid, ask, edge after fees and contracts available, to `paper/rain/dt=YYYY-MM-DD/part.parquet`
(view `rain_paper`). **It places no bets and sends no email.** The original model adds rain so far (NWS climate
reports), the ECMWF 14-day ensemble and 1990-2025 rain for any days left. `p_yes_long` uses ECMWF's 46-day forecast for
those later days, and `p_yes_ai` also mixes in ECMWF's AI ensemble; both come from dynamical.org's free archives. All
settings are frozen (`rain_model.json`, `rain_extra.json`). The pass rule is fixed in `kdata/rain.py`: at least 3c a
contract after fees and a lower Brier score than Kalshi's, with days 14-21 as the original model's test.

```bash
python update.py rain --any-day            # try it after day 21 too; uploads nothing
python update.py rain --score 2027-01      # after the month settles (needs the R2_* settings)
```

## Sports range bets (`update.py ranges`)

Kalshi's game ranges pay $1 if a stat lands between two bounds (inclusive, overtime counts). Buying a huge range at
99c makes ~1c, so it only pays if games land outside less than ~0.93% of the time (99c minus the taker fee).
`update.py ranges` pulls 15 seasons of games from public GitHub releases (NBA: sportsdataverse/ESPN schedules;
NFL: nflverse schedules and weekly team stats) into `data/ranges/` and, for each range, prints the historical
misses, the 95% upper bound on the miss rate, a normal and a fat-tailed (Student-t) fit, and the break-even.

```
python update.py ranges                                            # NBA totals, NFL totals, NFL team passing yards
python update.py ranges --sport nba --range 100-360 --center 217.5  # centre on tonight's over/under
python update.py ranges --sport nfl --stat pass --range 0-500 --pass-kind gross --price 0.985
```

NFL passing yards: net of sacks (the league's official team stat) by default; Kalshi's filing does not say which.

## Querying

```python
from kdata import db
con = db.connect()              # reads R2 directly (needs the four R2_* variables)
con = db.connect(local=True)    # or: pull changed files into data/ first, then read locally
con.execute("""
    select dt, ticker, fav_side, fav_ask, fav_ask_size, close_time
    from markets
    where fav_ask >= 0.97 and dt = (select max(dt) from markets)
    order by close_time
""").df()
```

Views: `series`, `events`, `markets`, `orderbooks`, `discovery`, `settled` (partition columns `dt` / `month`).
From the command line: `python update.py query "select ..."`, or the smoke workflow's `run` input.

## Alerts

If a daily step fails or the snapshot checks trip, the workflow goes red and emails you, once these secrets are
set (copy them from investr_data): `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `EMAIL_TO`, optional
`EMAIL_FROM`. Without them the alert step only logs. GitHub also emails failed scheduled runs by default.

## Kalshi API notes

- Base URL `https://api.elections.kalshi.com/trade-api/v2` serves every category, not just elections.
- `GET /markets` returns up to 1,000 per page and carries the best bid, best ask and size at the top of the book, so
  candidate screening needs no orderbook calls. It cannot filter by price.
- `GET /markets/orderbooks` takes up to 100 tickers as a repeated `tickers` key (a comma-joined list returns only
  the first book). Books list bids only.
- Markets settled before `GET /historical/cutoff`'s `market_settled_ts` are only in `/historical/markets`.
- Authenticated traffic is metered in tokens (Basic: 200 read tokens/s, about 20 requests/s). Anonymous limits are not
  published, so the client throttles itself to 5 requests/s (`KALSHI_RPS`).
- The `previous_*` price fields on settled markets are not the last pre-close price; don't use them for
  win/loss-rate checks.
- Taker fee = round_up(0.07 x M x C x P x (1 - P)); 100 contracts at 97c pay $0.21, and 1 contract pays $0.01.
