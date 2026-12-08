"""Backtest of very wide sports "range" bets: how often does a game land OUTSIDE a range like 100-360?

    python update.py ranges                                   # default report: NBA 100-360, NFL examples
    python update.py ranges --sport nba --range 100-360 --price 0.99
    python update.py ranges --sport nfl --stat pass --range 0-450 --center 230
    python update.py ranges --sport nfl --stat total --range 10-90 --seasons 10 --out ranges.md

Kalshi's range markets pay $1 if the stat lands "between" the bounds, inclusive at both ends, and overtime counts
(NBATOTAL / NFLTOTAL contract terms, and the football stat filing). Buying YES on a huge range at 99c wins about
1c, so one miss erases ~99 wins: the bet pays only if the true miss rate is under the break-even below.

    break-even miss rate = 1 - price - fee per contract       (taker fee, kdata/fees.py)

For each range the report gives:
    history   games in the window and how many landed outside (below / above)
    95% upper the most the miss rate could be given that record (exact binomial; 3/n "rule of three" at 0 misses)
    normal    a normal curve fitted to the game-to-game spread, centred on today's level
    t fit     the same with a Student-t whose fat tails are fitted to the data (more honest for rare events)

The fits work on residuals: each game minus its season's average (NBA, NFL passing yards) or minus the closing
over/under line (NFL totals; that is the market's own forecast, so the spread is the real game-day uncertainty).
The centre is the current season's average unless --center gives today's line.

Data, all free and pulled from GitHub releases (works from GitHub Actions and cloud sessions):
    NBA  sportsdataverse (ESPN) schedules: final scores incl. OT, season type (regular, play-in, playoffs)
    NFL  nflverse schedules (scores, OT, closing total line) and weekly team stats (passing yards, sack yards)

NFL passing yards: Kalshi's filing lists "passing yards" without saying gross or net of sacks. The league's
official team stat is NET passing yards (gross minus sack yards), which is what NFL.com and ESPN team boxes show,
so net is the default; gross (nflverse `passing_yards`) is shown too. Check the market's rules page before betting.
"""
from __future__ import annotations

import argparse
import io
import logging
import math
import re
import sys
from datetime import date

import numpy as np
import pandas as pd

from . import calibrate as cal
from . import fees, http, store

log = logging.getLogger("ranges")

NBA_SCHED = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/espn_nba_schedules/nba_schedule_{y}.parquet"
NFL_GAMES = "https://github.com/nflverse/nflverse-data/releases/download/schedules/games.csv"
NFL_TEAM = "https://github.com/nflverse/nflverse-data/releases/download/stats_team/stats_team_week_{y}.csv"

NBA_TYPES = {2: "regular", 3: "playoffs", 5: "play-in"}
NFL_PLAYOFF = {"WC", "DIV", "CON", "SB"}
DEFAULT_SEASONS = 15
TAILS = [0.0005, 0.001, 0.005, 0.01, 0.05, 0.5, 0.95, 0.99, 0.995, 0.999, 0.9995]


# ---- seasons ----

def nba_season(d: date) -> int:
    """Season label = the year it ends (2026-27 -> 2027), as the source files are named."""
    return d.year + 1 if d.month >= 8 else d.year


def nfl_season(d: date) -> int:
    """NFL season label = the year it starts (Jan-Feb playoffs belong to the previous year)."""
    return d.year if d.month >= 3 else d.year - 1


# ---- data ----

def _cache(name: str):
    return store.DATA / "ranges" / name


def nba_games(seasons: list[int], get=http.get, refresh: bool = False) -> pd.DataFrame:
    """One row per completed NBA game: date, teams, scores, total (OT included), periods, kind.
    All-Star games are dropped (exhibitions); the NBA Cup final is kept as a regular game."""
    frames = []
    for y in seasons:
        path = _cache(f"nba_{y}.parquet")
        current = y == max(seasons)
        if path.exists() and not (refresh or current):
            frames.append(pd.read_parquet(path))
            continue
        r = get(NBA_SCHED.format(y=y), timeout=120)
        s = pd.read_parquet(io.BytesIO(r.content))
        s = s[(s["status_type_name"] == "STATUS_FINAL") & (s["type_abbreviation"] != "ALLSTAR")
              & s["season_type"].isin(NBA_TYPES)]
        df = pd.DataFrame({
            "season": y,
            "date": pd.to_datetime(s["game_date"]).dt.date,
            "kind": s["season_type"].map(NBA_TYPES),
            "away": s["away_abbreviation"], "home": s["home_abbreviation"],
            "away_score": s["away_score"].astype(int), "home_score": s["home_score"].astype(int),
            "periods": s["status_period"].astype(int),
        })
        # All-Star games are not always tagged ALLSTAR (2016, 2017 show as regular EAST vs WEST): keep only
        # games between the season's real teams, i.e. teams with 20+ games
        n = pd.concat([df["away"], df["home"]]).value_counts()
        real = set(n[n >= 20].index)
        df = df[df["away"].isin(real) & df["home"].isin(real)].copy()
        df["total"] = df["away_score"] + df["home_score"]
        df["ot"] = (df["periods"] - 4).clip(lower=0)
        store.write_parquet(df, path)
        frames.append(df)
    out = pd.concat(frames, ignore_index=True)
    return out[out["total"] > 0].sort_values("date", ignore_index=True)


def nfl_games(seasons: list[int], get=http.get, refresh: bool = False) -> pd.DataFrame:
    """One row per completed NFL game: scores, total (OT included), OT flag, closing total line, kind."""
    path = _cache("nfl_games.parquet")
    if path.exists() and not refresh:
        g = pd.read_parquet(path)
    else:
        g = pd.read_csv(io.BytesIO(get(NFL_GAMES, timeout=120).content))
        g = g[g["total"].notna()]
        store.write_parquet(g, path)
    g = g[g["season"].isin(seasons)].copy()
    g["kind"] = np.where(g["game_type"].isin(NFL_PLAYOFF), "playoffs", "regular")
    g["date"] = pd.to_datetime(g["gameday"]).dt.date
    g["ot"] = g["overtime"].fillna(0).astype(int)
    for c in ("total", "away_score", "home_score"):
        g[c] = g[c].astype(int)
    return g[["season", "week", "date", "kind", "game_type", "away_team", "home_team", "away_score", "home_score",
              "total", "ot", "total_line"]].sort_values("date", ignore_index=True)


def nfl_passing(seasons: list[int], get=http.get, refresh: bool = False) -> pd.DataFrame:
    """One row per team per game: gross passing yards (nflverse `passing_yards`, from play-by-play), sack yards,
    and net = gross - sack yards (the league's official team passing yards)."""
    frames = []
    for y in seasons:
        path = _cache(f"nfl_team_{y}.parquet")
        current = y == max(seasons)
        if path.exists() and not (refresh or current):
            frames.append(pd.read_parquet(path))
            continue
        r = get(NFL_TEAM.format(y=y), timeout=120)
        if r.status_code == 404:
            continue
        t = pd.read_csv(io.BytesIO(r.content))
        sack = t["sack_yards_lost"].fillna(0)
        sack = -sack.abs()                       # nflverse stores sack yards as a negative number; be safe
        df = pd.DataFrame({
            "season": t["season"], "week": t["week"], "game_id": t["game_id"], "team": t["team"],
            "opponent": t["opponent_team"],
            "kind": np.where(t["season_type"] == "POST", "playoffs", "regular"),
            "gross": t["passing_yards"].fillna(0).astype(int),
            "sack_yards": (-sack).astype(int),
        })
        df["net"] = df["gross"] - df["sack_yards"]
        store.write_parquet(df, path)
        frames.append(df)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


# ---- stats ----

def binom_upper(k: int, n: int, conf: float = 0.95) -> float:
    """Exact (Clopper-Pearson) one-sided upper bound on a rate after k events in n trials. k=0 gives
    1 - (1-conf)^(1/n), about 3/n: the rule of three."""
    if n == 0:
        return 1.0
    if k >= n:
        return 1.0
    alpha = 1 - conf

    def cdf(p):                                  # P(X <= k)
        lp, lq = math.log(p), math.log1p(-p)
        return sum(math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq)
                   for i in range(k + 1))
    lo, hi = k / n, 1.0 - 1e-12
    for _ in range(100):
        mid = (lo + hi) / 2
        if cdf(mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def _lower_tail(x: float, df: float) -> float:
    return cal.t_tail(-x, df) if x < 0 else 1 - cal.t_tail(x, df)


def fit(resid: np.ndarray) -> dict:
    """Mean/SD of residuals and the Student-t degrees of freedom that fit them best (inf = normal)."""
    resid = resid[np.isfinite(resid)]
    mu, sd = float(resid.mean()), float(resid.std(ddof=1))
    df = cal.fit_t((resid - mu) / sd) if len(resid) >= 30 else None
    return {"mu": mu, "sd": sd, "df": df if df is not None else math.inf, "n": int(len(resid))}


def miss_fit(lo: float, hi: float, center: float, f: dict, half: float = 0.5) -> dict:
    """Chance of landing outside [lo, hi] (inclusive) under the normal and the fitted t, both around
    center + mean residual. Whole-number stats: below means <= lo - 1, so the cut sits at lo - half."""
    c = center + f["mu"]
    zl, zh = (lo - half - c) / f["sd"], (hi + half - c) / f["sd"]
    out = {"z_lo": zl, "z_hi": zh}
    for name, df in (("normal", math.inf), ("t", f["df"])):
        out[name] = _lower_tail(zl, df) + cal.t_tail(zh, df)
    return out


def breakeven(price: float, contracts: int = 100) -> tuple[float, float]:
    """(fee per contract, break-even miss rate) for buying YES at `price` as a taker."""
    f = fees.taker_fee(price, contracts) / contracts
    return f, 1 - price - f


def check_range(values: np.ndarray, resid: np.ndarray, lo: float, hi: float, center: float,
                price: float, contracts: int = 100) -> dict:
    values = values[np.isfinite(values)]
    below, above = int((values < lo).sum()), int((values > hi).sum())
    n = len(values)
    f = fit(resid)
    m = miss_fit(lo, hi, center, f)
    fee, be = breakeven(price, contracts)
    return {"lo": lo, "hi": hi, "n": n, "below": below, "above": above, "rate": (below + above) / n if n else float("nan"),
            "upper95": binom_upper(below + above, n), "normal": m["normal"], "t": m["t"], "df": f["df"],
            "z_lo": m["z_lo"], "z_hi": m["z_hi"], "sd": f["sd"], "center": center + f["mu"],
            "price": price, "fee": fee, "breakeven": be}


# ---- report ----

def _pct(x: float) -> str:
    if x != x:
        return "-"
    if x == 0:
        return "0%"
    if x < 1e-6:
        return "<0.0001%"
    return f"{100 * x:.4f}%" if x < 0.001 else f"{100 * x:.3f}%" if x < 0.01 else f"{100 * x:.2f}%"


def _df(df: float) -> str:
    return "normal" if math.isinf(df) else f"{df:g}"


def dist_table(groups: dict[str, np.ndarray], unit: str = "") -> list[str]:
    head = "| | games | min | " + " | ".join(f"{100 * q:g}%" for q in TAILS) + " | max |"
    out = [head, "|---|---:|---:|" + "---:|" * len(TAILS) + "---:|"]
    for name, v in groups.items():
        v = v[np.isfinite(v)]
        if not len(v):
            continue
        qs = np.quantile(v, TAILS)
        out.append(f"| {name} | {len(v):,} | {v.min():.0f} | " + " | ".join(f"{q:.0f}" for q in qs)
                   + f" | {v.max():.0f} |")
    return out + [""]


def range_table(rows: list[dict], label: str = "range") -> list[str]:
    out = [f"| {label} | games | below | above | miss rate | 95% upper | normal fit | t fit (df) | break-even @ price | verdict |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in rows:
        worst = max(r["upper95"], r["t"])
        verdict = ("OK on all three" if worst < r["breakeven"] else
                   "history says no" if r["rate"] >= r["breakeven"] else
                   "fit or bound above break-even")
        out.append(f"| {r['lo']:g}-{r['hi']:g} | {r['n']:,} | {r['below']} | {r['above']} | {_pct(r['rate'])} "
                   f"| {_pct(r['upper95'])} | {_pct(r['normal'])} | {_pct(r['t'])} ({_df(r['df'])}) "
                   f"| {_pct(r['breakeven'])} @ {100 * r['price']:g}c | {verdict} |")
    return out + [""]


def extremes(df: pd.DataFrame, col: str, cols: list[str], k: int = 3) -> list[str]:
    lo, hi = df.nsmallest(k, col), df.nlargest(k, col)
    out = ["| | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    for tag, part in (("lowest", lo), ("highest", hi)):
        for _, r in part.iterrows():
            out.append(f"| {tag} | " + " | ".join(str(r[c]) for c in cols) + " |")
    return out + [""]


def parse_range(s: str) -> tuple[float, float]:
    """'100-360', '100 to 360', '-20-450' -> (lo, hi)."""
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*(?:-|to|:|,)\s*(-?\d+(?:\.\d+)?)\s*", s)
    if not m:
        raise ValueError(f"range must look like 100-360, got {s!r}")
    lo, hi = float(m.group(1)), float(m.group(2))
    return (lo, hi) if lo <= hi else (hi, lo)


def nba_section(games: pd.DataFrame, ranges: list[tuple[float, float]], price: float, center: float | None,
                contracts: int) -> list[str]:
    cur = games["season"].max()
    reg = games[games["kind"] != "playoffs"]
    season_mean = reg.groupby("season")["total"].mean()
    resid = (games["total"] - games["season"].map(season_mean)).to_numpy(float)
    c = center if center is not None else float(season_mean.get(cur, season_mean.iloc[-1]))
    first, last = games["date"].min(), games["date"].max()
    out = ["## NBA: combined final score (overtime included)", "",
           f"{len(games):,} games from {first} to {last} ({games['season'].nunique()} seasons, All-Star games excluded). "
           f"{int((games['ot'] > 0).sum()):,} went to overtime ({(games['ot'] > 0).mean():.1%}).", "",
           dist_table({"all games": games["total"].to_numpy(float),
                       "regular + play-in": games.loc[games["kind"] != "playoffs", "total"].to_numpy(float),
                       "playoffs": games.loc[games["kind"] == "playoffs", "total"].to_numpy(float),
                       f"this season ({cur - 1}-{str(cur)[-2:]})": games.loc[games["season"] == cur, "total"].to_numpy(float)}),
           "Average total by season: " + ", ".join(f"{s - 1}-{str(s)[-2:]} {m:.0f}" for s, m in season_mean.items()), "",
           "### Range check", "",
           f"Fits are centred on {'your --center' if center is not None else 'this season’s average'} ({c:.1f}) with "
           f"game-to-game SD {np.nanstd(resid, ddof=1):.1f} points (each game minus its season average).", "",
           range_table([check_range(games["total"].to_numpy(float), resid, lo, hi, c, price, contracts) for lo, hi in ranges]),
           "### Most extreme games", "",
           extremes(games, "total", ["date", "kind", "away", "away_score", "home", "home_score", "ot", "total"])]
    return out


def nfl_section(games: pd.DataFrame, passing: pd.DataFrame, total_ranges, pass_ranges, price: float,
                center_total: float | None, center_pass: float | None, contracts: int, pass_kind: str = "net") -> list[str]:
    out = ["## NFL: combined final score (overtime included)", "",
           f"{len(games):,} games from {games['date'].min()} to {games['date'].max()} "
           f"({games['season'].nunique()} seasons). {int(games['ot'].sum()):,} went to overtime ({games['ot'].mean():.1%}).", "",
           dist_table({"all games": games["total"].to_numpy(float),
                       "regular": games.loc[games["kind"] == "regular", "total"].to_numpy(float),
                       "playoffs": games.loc[games["kind"] == "playoffs", "total"].to_numpy(float)})]
    lined = games[games["total_line"].notna()]
    resid = (lined["total"] - lined["total_line"]).to_numpy(float)
    c = center_total if center_total is not None else float(lined.loc[lined["season"] == lined["season"].max(), "total_line"].mean())
    out += ["### Range check: game total", "",
            f"Fits use each game's miss versus its closing over/under (SD {np.std(resid, ddof=1):.1f} points), centred on "
            f"{'your --center' if center_total is not None else 'this season’s average line'} ({c:.1f}). Pass --center with "
            "the game's own line for a sharper number.", "",
            range_table([check_range(games["total"].to_numpy(float), resid, lo, hi, c, price, contracts)
                         for lo, hi in total_ranges]),
            extremes(games, "total", ["date", "game_type", "away_team", "away_score", "home_team", "home_score", "ot", "total"])]
    if passing is None or passing.empty:
        return out + ["No team passing data.", ""]
    cur = passing["season"].max()
    season_mean = passing.groupby("season")[pass_kind].mean()
    presid = (passing[pass_kind] - passing["season"].map(season_mean)).to_numpy(float)
    pc = center_pass if center_pass is not None else float(season_mean.get(cur))
    out += ["## NFL: one team's passing yards in a game", "",
            f"{len(passing):,} team-games ({passing['season'].min()}-{passing['season'].max()}). "
            "**Net** = gross minus yards lost on sacks: the league's official team stat (NFL.com, ESPN box scores). "
            "**Gross** = yards on completed passes only. Kalshi's filing does not say which; net is lower and has the longer "
            "low tail (it can go negative). Ranges below are checked on "
            f"**{pass_kind}**; rerun with --pass-kind for the other.", "",
            dist_table({"net, all": passing["net"].to_numpy(float), "gross, all": passing["gross"].to_numpy(float),
                        "net, playoffs": passing.loc[passing["kind"] == "playoffs", "net"].to_numpy(float),
                        f"net, {cur}": passing.loc[passing["season"] == cur, "net"].to_numpy(float)}),
            f"Fits centred on {'your --center-pass' if center_pass is not None else f'the {cur} average'} ({pc:.0f}), "
            f"SD {np.std(presid, ddof=1):.0f} yards. A team's own average differs from the league's by up to ~60 yards, so "
            "centre on the matchup when you can.", "",
            range_table([check_range(passing[pass_kind].to_numpy(float), presid, lo, hi, pc, price, contracts)
                         for lo, hi in pass_ranges]),
            extremes(passing, pass_kind, ["season", "week", "kind", "team", "opponent", "gross", "sack_yards", "net"])]
    return out


RULES = """## What Kalshi's rules say

- **Overtime counts.** Whole-game totals include every overtime period (NBATOTAL, NFLTOTAL terms; football stat filing).
- **"Between" is inclusive**: a total equal to either bound wins.
- **Source**: the league first, then ESPN / Fox / NFL.com / the broadcaster.
- **Postponed or cancelled**: stays open if replayed within 48 hours; otherwise it settles at the "last fair price"
  set by Kalshi, not at $1. That is not a loss on a 99c range, but it is not the 1% either. NFL: a game stopped after
  55 minutes, or declared final by the league, settles on the stats so far.
- **Passing yards**: the filing lists the stat without defining gross vs net of sacks. Read the market's own rules.
"""


NBA_RANGES = ((100, 360), (140, 320), (160, 290), (170, 280))
NFL_TOTAL_RANGES = ((0, 120), (5, 100), (10, 90), (15, 80))
NFL_PASS_RANGES = ((-50, 600), (0, 500), (25, 450), (50, 400))


def report(sport: str = "all", nba_ranges=NBA_RANGES, nfl_total_ranges=NFL_TOTAL_RANGES, nfl_pass_ranges=NFL_PASS_RANGES,
           price: float = 0.99, seasons: int = DEFAULT_SEASONS, center: float | None = None,
           center_pass: float | None = None, contracts: int = 100, pass_kind: str = "net",
           today: date | None = None, get=http.get, refresh: bool = False) -> str:
    today = today or date.today()
    fee, be = breakeven(price, contracts)
    lines = ["# Wide range bets: how often does a game land outside?", "",
             f"Buying YES at {100 * price:g}c as a taker costs {100 * fee:.2f}c a contract in fees (at {contracts} contracts), "
             f"so the bet breaks even if it misses **{_pct(be)}** of the time or less. "
             "**95% upper** is the highest miss rate the record still allows; **t fit** extends the fitted curve into the "
             "tail. With few or no misses on record, trust the upper bound and the t fit over the raw rate.", "",
             RULES]
    if sport in ("all", "nba"):
        cur = nba_season(today)
        g = nba_games(list(range(cur - seasons + 1, cur + 1)), get=get, refresh=refresh)
        lines += nba_section(g, list(nba_ranges), price, center if sport == "nba" else None, contracts)
    if sport in ("all", "nfl"):
        cur = nfl_season(today)
        yrs = list(range(cur - seasons + 1, cur + 1))
        g = nfl_games(yrs, get=get, refresh=refresh)
        p = nfl_passing(yrs, get=get, refresh=refresh)
        lines += nfl_section(g, p, list(nfl_total_ranges), list(nfl_pass_ranges), price,
                             center if sport == "nfl" else None, center_pass, contracts, pass_kind)
    lines += ["Data: NBA from sportsdataverse's ESPN schedules; NFL from nflverse (schedules, weekly team stats). "
              "Rerun with `--refresh` to pull the latest games.", ""]
    return "\n".join(_flat(lines))


def _flat(items) -> list[str]:
    out = []
    for x in items:
        out.extend(_flat(x) if isinstance(x, list) else [x])
    return out


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="update.py ranges")
    ap.add_argument("--sport", choices=["all", "nba", "nfl"], default="all")
    ap.add_argument("--stat", choices=["total", "pass"], default="total",
                    help="NFL only: which stat --range applies to (game total or one team's passing yards)")
    ap.add_argument("--range", action="append", default=[], help="LO-HI, repeatable, e.g. 100-360")
    ap.add_argument("--price", type=float, default=0.99, help="YES price in dollars (default 0.99)")
    ap.add_argument("--contracts", type=int, default=100, help="order size, for the fee rounding (default 100)")
    ap.add_argument("--seasons", type=int, default=DEFAULT_SEASONS, help=f"seasons of history (default {DEFAULT_SEASONS})")
    ap.add_argument("--center", type=float, help="today's expected total (e.g. the over/under line)")
    ap.add_argument("--center-pass", type=float, help="today's expected passing yards for the team")
    ap.add_argument("--pass-kind", choices=["net", "gross"], default="net")
    ap.add_argument("--refresh", action="store_true", help="re-download every season, not just the current one")
    ap.add_argument("--out", help="also write the report to this file")
    a = ap.parse_args(argv)
    rs = [parse_range(r) for r in a.range]
    kw = {}
    if a.sport == "nba" and rs:
        kw["nba_ranges"] = rs
    elif rs and a.stat == "pass":
        kw["nfl_pass_ranges"] = rs
    elif rs:
        kw["nfl_total_ranges"] = rs
    text = report(a.sport, price=a.price, seasons=a.seasons, center=a.center, center_pass=a.center_pass,
                  contracts=a.contracts, pass_kind=a.pass_kind, refresh=a.refresh, **kw)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
