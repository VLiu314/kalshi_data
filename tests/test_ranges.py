import io
import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

from kdata import ranges, store


class Resp:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content, self.status_code = content, status_code


def test_rule_of_three_and_binomial_bound():
    assert ranges.binom_upper(0, 3000) == pytest.approx(3 / 3000, rel=0.01)
    u = ranges.binom_upper(5, 1000)                  # exact 95% upper for 5/1000 is ~1.05%
    assert 0.0100 < u < 0.0110
    assert ranges.binom_upper(0, 0) == 1.0


def test_parse_range():
    assert ranges.parse_range("100-360") == (100, 360)
    assert ranges.parse_range("360 to 100") == (100, 360)
    assert ranges.parse_range("-50-600") == (-50, 600)
    with pytest.raises(ValueError):
        ranges.parse_range("wide")


def test_breakeven_at_99c():
    fee, be = ranges.breakeven(0.99, 100)            # 0.07*100*0.99*0.01 = 0.0693 -> $0.07 -> 0.07c each
    assert fee == pytest.approx(0.0007)
    assert be == pytest.approx(0.0093)


def test_check_range_bounds_are_inclusive_and_fits_track_normal():
    rng = np.random.default_rng(0)
    v = np.round(rng.normal(200, 20, 50000))
    r = ranges.check_range(np.append(v, [100, 300]), v - 200, 100, 300, 200, 0.99)
    assert r["below"] == (v < 100).sum() and r["above"] == (v > 300).sum()
    r = ranges.check_range(v, v - 200, 160, 240, 200, 0.99)
    assert r["rate"] == pytest.approx(r["normal"], rel=0.1)   # +-2 SD: ~4.4% both ways
    assert r["t"] == pytest.approx(r["normal"], rel=0.2)


def _nba_parquet():
    rows = []
    teams = ["SA", "MEM", "BOS", "LAL"]
    for i in range(40):
        a, h = teams[i % 4], teams[(i + 1) % 4]
        rows.append({"status_type_name": "STATUS_FINAL", "type_abbreviation": "STD", "season_type": 2,
                     "game_date": date(2026, 11, 1 + i % 28), "away_abbreviation": a, "home_abbreviation": h,
                     "away_score": 110, "home_score": 105 + i % 3, "status_period": 5 if i == 0 else 4})
    # All-Star game not tagged ALLSTAR (as in 2016-17), one tagged, one postponed game, one playoff game
    rows.append({**rows[1], "away_abbreviation": "EAST", "home_abbreviation": "WEST", "away_score": 190, "home_score": 182})
    rows.append({**rows[1], "type_abbreviation": "ALLSTAR"})
    rows.append({**rows[1], "status_type_name": "STATUS_POSTPONED"})
    rows.append({**rows[1], "season_type": 3, "away_score": 90, "home_score": 88})
    buf = io.BytesIO()
    pd.DataFrame(rows).to_parquet(buf, index=False)
    return buf.getvalue()


def test_nba_games_parses_and_drops_all_star(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    data = _nba_parquet()
    g = ranges.nba_games([2027], get=lambda url, **k: Resp(data))
    assert len(g) == 41
    assert set(g["kind"]) == {"regular", "playoffs"}
    assert g["total"].max() < 300
    assert g.loc[g["periods"] == 5, "ot"].tolist() == [1]


def test_nfl_net_passing_subtracts_sacks(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA", tmp_path)
    csv = ("season,week,team,season_type,game_id,opponent_team,passing_yards,sack_yards_lost\n"
           "2026,1,NYJ,REG,g1,DEN,45,-55\n2026,1,DEN,REG,g1,NYJ,300,0\n2026,19,DEN,POST,g2,KC,250,-20\n").encode()
    p = ranges.nfl_passing([2026], get=lambda url, **k: Resp(csv))
    assert p["net"].tolist() == [-10, 300, 230]
    assert p["kind"].tolist() == ["regular", "regular", "playoffs"]


def test_seasons_labels():
    assert ranges.nba_season(date(2026, 12, 8)) == 2027
    assert ranges.nba_season(date(2027, 5, 1)) == 2027
    assert ranges.nfl_season(date(2027, 1, 10)) == 2026
    assert ranges.nfl_season(date(2026, 12, 8)) == 2026
