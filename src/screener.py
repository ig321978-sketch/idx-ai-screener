"""Watchlist screening into Tier 1 / Tier 2 candidates."""

from __future__ import annotations

import logging
from typing import Any

from src.config import MAX_GEMINI_CANDIDATES, load_watchlist, normalize_ticker
from src.data_fetcher import fetch_ohlcv, pause_between_requests
from src.indicators import (
    MA_BREAKOUT_MA,
    MA_BULLISH_ALIGNED,
    MA_GOLDEN_CROSS,
    compute_indicators,
)

logger = logging.getLogger(__name__)

TIER_1 = 1
TIER_2 = 2
FLAG_NEEDS_VOLUME = "NEEDS_VOLUME_CONFIRMATION"

VOL_RATIO_CAP = 3.0
BONUS_SAR_FLIP = 1.0
BONUS_GOLDEN_CROSS = 1.5
BONUS_BULLISH_ALIGNED = 1.0
BONUS_BREAKOUT_MA = 0.7


def composite_score(snapshot: dict[str, Any]) -> float:
    """Score = capped vol_ratio + SAR-flip bonus + MA-structure bonus.

    vol_ratio is capped at 3.0 so a single volume spike cannot dominate.
    """
    score = min(float(snapshot.get("vol_ratio") or 0.0), VOL_RATIO_CAP)
    if snapshot.get("sar_just_flipped"):
        score += BONUS_SAR_FLIP
    status = snapshot.get("ma_status")
    if status == MA_GOLDEN_CROSS:
        score += BONUS_GOLDEN_CROSS
    elif status == MA_BULLISH_ALIGNED:
        score += BONUS_BULLISH_ALIGNED
    elif status == MA_BREAKOUT_MA:
        score += BONUS_BREAKOUT_MA
    return score


def classify_tier(snapshot: dict[str, Any]) -> tuple[int | None, list[str]]:
    flags: list[str] = []
    close = snapshot["close"]
    ma10 = snapshot["ma10"]
    ma20 = snapshot["ma20"]
    rsi = snapshot["rsi14"]
    vol_ratio = snapshot["vol_ratio"]
    sar_bullish = snapshot["sar_bullish"]

    price_above_mas = close > ma10 and close > ma20
    if not (sar_bullish and price_above_mas):
        return None, flags

    if 45 <= rsi <= 68 and vol_ratio >= 1.2:
        return TIER_1, flags

    if 45 <= rsi <= 70 and vol_ratio < 1.2:
        flags.append(FLAG_NEEDS_VOLUME)
        return TIER_2, flags

    return None, flags


def analyze_ticker(ticker: str) -> dict[str, Any]:
    code = normalize_ticker(ticker)
    frame = fetch_ohlcv(code)
    snapshot = compute_indicators(frame, code)
    tier, flags = classify_tier(snapshot)
    snapshot["tier"] = tier
    snapshot["flags"] = flags
    snapshot["score"] = composite_score(snapshot)
    return snapshot


def screen_watchlist(
    tickers: list[str] | None = None,
    max_candidates: int = MAX_GEMINI_CANDIDATES,
) -> dict[str, Any]:
    names = [normalize_ticker(t) for t in (tickers or load_watchlist())]
    analyzed: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []

    for i, ticker in enumerate(names):
        try:
            snapshot = analyze_ticker(ticker)
            analyzed.append(snapshot)
            logger.info(
                "%s close=%.2f ma10=%.2f ma20=%.2f rsi=%.2f sar=%.2f vol_ratio=%.2f tier=%s",
                ticker,
                snapshot["close"],
                snapshot["ma10"],
                snapshot["ma20"],
                snapshot["rsi14"],
                snapshot["sar_value"],
                snapshot["vol_ratio"],
                snapshot["tier"],
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Lewati %s: %s", ticker, exc)
            failed.append({"ticker": ticker, "error": str(exc)})
        if i < len(names) - 1:
            pause_between_requests()

    candidates = [row for row in analyzed if row.get("tier") in (TIER_1, TIER_2)]
    candidates.sort(
        key=lambda row: (
            -float(row["score"]),
            0 if row["tier"] == TIER_1 else 1,
            row["ticker"],
        )
    )
    selected = candidates[:max_candidates]
    return {
        "analyzed": analyzed,
        "candidates": candidates,
        "selected": selected,
        "failed": failed,
    }
