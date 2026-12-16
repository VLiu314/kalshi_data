# Notes at the bottom of the morning email

Each "## Heading" below becomes one entry under "How to read this". Add, edit or remove entries freely; the
next email picks them up. `code` and **bold** render in the HTML email.

## Columns
**Header**: the screen's rules and the time the prices were read (the morning snapshot). Prices may have moved
by the time you look.

**Sections**: one table per watchlist group (WTI, DOGE, YouTube, Strait of Hormuz) for markets closing within
48 hours whose favorite side asks 0.97-0.99; then card spend (any close date, Carbon Arc model at least 95%, at least 10 days of the month in);
then the best of everything else on Kalshi closing within 48 hours (outside the watchlist, no sports), split into
markets we can model and those we can't yet.

**Market**: short name, condition and period, built from Kalshi's own fields, e.g. "WTI > $89.99, Dec 8" means
the market on WTI settling above $89.99 on Dec 8. Click it to open the market on Kalshi.

**Side**: the side to buy, the favorite: the side with the higher price (YES or NO).

**Price**: the best ask for that side, in dollars per contract that pays $1 if it wins.

**Model lose %**: the model's chance the side loses. This is the number Edge uses: the normal curve, raised to
the history floor where history shows more losses at that distance (see Model).

**Curve lose %** (grey): the normal curve alone, before the history floor. When it is much smaller than Model
lose %, the floor is doing the work. Blank for PortWatch rows, which have no floor.

**Price lose %**: the loss chance the price implies, 1 - price. 0.97 means 3.0.

**Edge**: model's expected profit per contract, in cents, after Kalshi's taker fee (see below).

**Size**: contracts offered from the best ask up to 0.99, all of which you could buy without paying more than
99c.

**Profit**: what buying all of Size pays, in dollars, after the taker fee, if the side wins.

**Closes**: time until trading stops (min, h = hours, d = days).

**Basis**: what the model rests on: today's price and how many standard deviations (SD) away the strike is (WTI,
DOGE), the artist's average daily views (YouTube), the projected final value (card spend, PortWatch), with the
date the data runs through.

## Lose %
Three numbers for the same thing, the chance the side loses. "Model 0.5, Curve 0.1, Price 3.0" reads: the normal
curve says 0.1%, history at that distance says 0.5% (so the model uses 0.5%), and the market charges as if it
loses 3%. A blank Model means there is no model for that market yet (the "no model yet" table).

## Model
How the model's chance is worked out. **WTI and DOGE**: lognormal with no drift, using the daily volatility of
the last 60 days of daily moves (DOGE from Coinbase, WTI from Kalshi's own settled WTI values); the note shows
how many standard deviations (SD) the strike is from today's price over the time left. "Ever above/below"
markets (monthly or annual highs and lows) also use the high or low so far, and count the chance of touching the
strike at any point. Because big moves happen far more often than a normal curve says, the loss chance is
never set below what history showed at that distance: in a backtest of four years of DOGE, a strike 3 SD away
was crossed about 1% of the time a day ahead and touched about 3% of the time within a week, against 0.13% and
0.27% from the normal curve; over twenty years of WTI, a strike 3 SD below was hit within a month about 1.8% of the
time (`update.py calibrate`; WTI falls further more often than it rises, so downside strikes get the bigger floor).
**Crypto** (BTC, ETH, SOL, XRP, DOGE, SHIB, mostly in the "outside the watchlist" tables): the same lognormal
model on Coinbase prices, with the same kind of history floor from four years of each coin. Kalshi settles on CF
Benchmarks' indexes, which Coinbase feeds and tracks closely. BNB and HYPE have no Coinbase market, so no model.
**YouTube**: a normal distribution of the artist's daily views from the last 60 daily
values Kalshi settled on (or past weekly highs if there are no daily markets); "at any point" markets use the
chance that any day left beats the strike; each day's chance is floored at how often past settles went that far
above the average (views spike up much more often than a normal curve says). **Card spend**: the Carbon Arc month-to-date projection: final =
month so far + (share of last year's month still to come) x (YoY for the days left). Carbon Arc's daily figure
is a running month-to-date YoY, so its latest point is this month's rate so far. The days left run at a blend of
that rate and the average of the last 3 months, leaning on this month more as days come in (early days can be far
off: in Dec 2026 most card prisms opened 5-20 points below their recent months). Kalshi pays on Carbon Arc's first
print; Carbon Arc then restates past months upward (1-20 points within days of settling), so the last-3-months
level is taken down by the series' own gap between restated values and Kalshi's payouts for those months. This
month's own data is on the panel the first print will use, so it is not cut. SD: share still to come x the spread
of the last 12 months, widened by half the gap between this month's rate and the 3-month level. Loss chances are
floored at how often a month moved that far from its 3-month level (588 company-months: 2 SD about 7% each way,
3 SD about 2%, vs 2.3% and 0.13% for the normal curve). **Hormuz and other chokepoints** (Suez, Panama, Bab el-Mandeb): IMF
PortWatch daily transit calls, the source Kalshi settles on. Days of the week already reported count as known;
each day still to come is drawn from the last 28 days. Weekly totals use a normal approximation; "top day"
markets use the share of the last 28 days above the strike, so a count not seen in 28 days scores as impossible.

## Edge
Expected profit per contract in cents after Kalshi's taker fee, if the model is right: model win chance minus
price minus the fee per contract. The fee is rounded up to the cent per order, so it is about 0.2c a contract
on 100 contracts at 0.97 but a full 1c on a single contract. Positive (green): the model thinks the side is
underpriced after fees. Negative (red): the price is richer than the model. At 97-99c the edge is small next to
how unsure the model is, so read it as a ranking, not a promise.

## Caveats
PortWatch publishes once a week (Tuesdays around 9 AM ET, after this email) and runs about a week behind, so
on most mornings a chokepoint week is all projection, not data.

These are simple models. Even with the historical floor, treat a 99% from the model as "unlikely to lose", not
"can't lose". The card spend restatement cut assumes this month's
first print is on the same panel as its month-to-date data; that gets checked when December settles (Jan 5). YouTube channel views
from the YouTube API are a trend check only; Kalshi settles on YouTube Charts' numbers.
