"""Kalshi trading fees (fee schedule effective July 7, 2026: https://kalshi.com/docs/kalshi-fee-schedule.pdf).

    taker fee = round_up(0.07   * M * C * P * (1 - P))
    maker fee = round_up(0.0175 * M * C * P * (1 - P))   # M defaults to 0 for makers unless a series sets it

P = price in dollars, C = contracts, M = the series multiplier. Fees are charged per order and rounded
up to the cent, which matches every row of the schedule's table (e.g. 1 contract at $0.99 -> $0.01,
100 at $0.95 -> $0.34). There is no settlement fee.
"""
from __future__ import annotations

import math

TAKER_RATE = 0.07
MAKER_RATE = 0.0175


def _round_up(x: float, step: float) -> float:
    # small epsilon so 1.75 stays 1.75 instead of floating up to 1.76
    return round(math.ceil(x / step - 1e-9) * step, 6)


def fee(price: float, contracts: float, rate: float, multiplier: float = 1.0, step: float = 0.01) -> float:
    if not 0 <= price <= 1:
        raise ValueError(f"price must be in dollars between 0 and 1, got {price}")
    if contracts <= 0 or multiplier == 0:
        return 0.0
    return _round_up(rate * multiplier * contracts * price * (1 - price), step)


def taker_fee(price: float, contracts: float, multiplier: float = 1.0) -> float:
    return fee(price, contracts, TAKER_RATE, multiplier)


def maker_fee(price: float, contracts: float, multiplier: float = 0.0) -> float:
    return fee(price, contracts, MAKER_RATE, multiplier)


def net_return(price: float, contracts: float, multiplier: float = 1.0) -> float:
    """Return on capital if the contract wins, after the taker fee: (payout - cost - fee) / (cost + fee)."""
    cost = price * contracts
    f = taker_fee(price, contracts, multiplier)
    return (contracts - cost - f) / (cost + f)
