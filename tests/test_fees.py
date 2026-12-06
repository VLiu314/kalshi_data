import pytest

from kdata import fees

# (price, fee for 1 contract, fee for 100 contracts) from the fee schedule's taker table (effective 2026-07-07)
TABLE = [
    (0.01, 0.01, 0.07), (0.05, 0.01, 0.34), (0.10, 0.01, 0.63), (0.15, 0.01, 0.90), (0.20, 0.02, 1.12),
    (0.25, 0.02, 1.32), (0.30, 0.02, 1.47), (0.35, 0.02, 1.60), (0.40, 0.02, 1.68), (0.45, 0.02, 1.74),
    (0.50, 0.02, 1.75), (0.55, 0.02, 1.74), (0.60, 0.02, 1.68), (0.65, 0.02, 1.60), (0.70, 0.02, 1.47),
    (0.75, 0.02, 1.32), (0.80, 0.02, 1.12), (0.85, 0.01, 0.90), (0.90, 0.01, 0.63), (0.95, 0.01, 0.34),
    (0.99, 0.01, 0.07),
]


@pytest.mark.parametrize("price,one,hundred", TABLE)
def test_taker_fee_matches_schedule_table(price, one, hundred):
    assert fees.taker_fee(price, 1) == pytest.approx(one)
    assert fees.taker_fee(price, 100) == pytest.approx(hundred)


def test_multiplier_zero_and_maker_default():
    assert fees.taker_fee(0.5, 100, multiplier=0) == 0
    assert fees.maker_fee(0.5, 100) == 0                     # makers pay nothing unless the series sets M
    assert fees.maker_fee(0.5, 100, multiplier=1) == pytest.approx(0.44)  # 0.0175*100*0.25 = 0.4375 -> 0.44


def test_net_return_at_97c():
    # 100 contracts at 0.97: cost 97.00, fee ceil(0.2037)=0.21, payout 100 -> 2.79 / 97.21
    assert fees.net_return(0.97, 100) == pytest.approx(2.79 / 97.21)


def test_rejects_cents():
    with pytest.raises(ValueError):
        fees.taker_fee(97, 1)
