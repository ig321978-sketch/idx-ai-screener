"""Shared rules for the 5-trading-day swing: entry thresholds and ATR levels."""

from __future__ import annotations

from src.config import CATEGORY_BLUECHIP

RSI_MIN = 50.0
RSI_MAX = 70.0
VOL_RATIO_MIN = 1.5
MAX_HOLD_DAYS = 5

ATR_STOP_MIN = 1.0
ATR_STOP_MAX = 1.5
RISK_PCT_BLUECHIP = 3.0
RISK_PCT_MIDCAP = 4.0
TP1_RISK_MULTIPLE = 1.5
TP2_RISK_MULTIPLE = 2.5


def risk_pct_target(category: str) -> float:
    return RISK_PCT_BLUECHIP if category == CATEGORY_BLUECHIP else RISK_PCT_MIDCAP


def atr_stop(price: float, atr: float, category: str) -> float:
    """Stop 1.5 ATR below price.

    If that is wider than the category risk target (3% / 4%), tighten to the
    target, but never closer than 1 ATR so normal daily noise does not hit it.
    """
    target = price * risk_pct_target(category) / 100.0
    distance = max(ATR_STOP_MIN * atr, min(ATR_STOP_MAX * atr, target))
    return price - distance


def risk_targets(price: float, stop: float) -> tuple[float, float]:
    """TP1 and TP2 as multiples of the distance between price and stop."""
    risk = price - stop
    return price + TP1_RISK_MULTIPLE * risk, price + TP2_RISK_MULTIPLE * risk
