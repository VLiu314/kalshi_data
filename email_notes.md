# Notes at the bottom of the morning email

Each "## Heading" below becomes one entry under "How to read this". Add, edit or remove entries freely; the
next email picks them up. `code` and **bold** render in the HTML email.

## Columns
**Side** and **Price**: the side to buy (the favorite) and its best ask. **Size**: contracts offered from that
ask up to 0.99. **Profit**: what those contracts pay, after Kalshi's taker fee, if the side wins. **Closes**:
time until trading stops (h = hours, d = days). **Basis**: what the model rests on (spot and how many SD away
the strike is, or the projected final value). Prices are from the morning snapshot (time in the header), so
they may have moved by the time you look. Click a market to open it on Kalshi.

## Lose %
The chance the side loses: the model's figure first, then what the price implies (1 - price). "0.5 vs 3.0" means
the model thinks this loses half a percent of the time while the market charges as if it loses 3%.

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
**YouTube**: a normal distribution of the artist's daily views from the last 60 daily
values Kalshi settled on (or past weekly highs if there are no daily markets); "at any point" markets use the
chance that any day left beats the strike; each day's chance is floored at how often past settles went that far
above the average (views spike up much more often than a normal curve says). **Card spend**: the Carbon Arc month-to-date projection: final =
month so far + (share of the month still to come) x (average daily YoY so far); its SD is that share times the
spread of the last 12 monthly values. **Hormuz and other chokepoints** (Suez, Panama, Bab el-Mandeb): IMF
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
"can't lose". Card spend values are revised upward after
Kalshi settles (Kalshi pays on an early, lower reading), and that is not in the model yet. YouTube channel views
from the YouTube API are a trend check only; Kalshi settles on YouTube Charts' numbers.
