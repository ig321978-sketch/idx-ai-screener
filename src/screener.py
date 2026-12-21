"""Watchlist screening into Tier 1 / Tier 2 candidates."""

from __future__ import annotations

import logging
from typing import Any

from src.config import (
    CATEGORY_BLUECHIP,
    CATEGORY_MIDCAP,
    MAX_GEMINI_CANDIDATES,
    WATCHLIST_BLUECHIP_KEY,
    WATCHLIST_MIDCAP_KEY,
    liquidity_threshold_idr,
    load_watchlist_groups,
    normalize_ticker,
    ticker_category,
)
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
FLAG_LOW_LIQUIDITY = "LOW_LIQUIDITY"

VOL_RATIO_CAP = 3.0
BONUS_TIER_1 = 2.0
BONUS_SAR_FLIP = 1.0
BONUS_GOLDEN_CROSS = 1.5
BONUS_BULLISH_ALIGNED = 1.0
BONUS_BREAKOUT_MA = 0.7

BLUECHIP_RSI_TIER1 = (45.0, 68.0)
BLUECHIP_RSI_TIER2_MAX = 70.0
BLUECHIP_VOL_TIER1 = 1.2
MIDCAP_RSI_TIER1 = (45.0, 72.0)
MIDCAP_RSI_TIER2_MAX = 75.0
MIDCAP_VOL_TIER1 = 1.5


def composite_score(snapshot: dict[str, Any]) -> float:
    """Score = tier bonus + capped vol_ratio + SAR-flip bonus + MA-structure bonus.

    vol_ratio is capped at 3.0 so a single volume spike cannot dominate.
    """
    score = min(float(snapshot.get("vol_ratio") or 0.0), VOL_RATIO_CAP)
    if snapshot.get("tier") == TIER_1:
        score += BONUS_TIER_1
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


def _liquidity_ok(snapshot: dict[str, Any]) -> bool:
    category = snapshot.get("category") or CATEGORY_MIDCAP
    tx_value = float(snapshot.get("tx_value_idr") or 0.0)
    return tx_value >= liquidity_threshold_idr(category)


def classify_tier(snapshot: dict[str, Any]) -> tuple[int | None, list[str]]:
    flags: list[str] = []
    close = snapshot["close"]
    ma10 = snapshot["ma10"]
    ma20 = snapshot["ma20"]
    rsi = snapshot["rsi14"]
    vol_ratio = snapshot["vol_ratio"]
    sar_bullish = snapshot["sar_bullish"]
    category = snapshot.get("category") or CATEGORY_MIDCAP

    if not _liquidity_ok(snapshot):
        flags.append(FLAG_LOW_LIQUIDITY)

    price_above_mas = close > ma10 and close > ma20
    if not (sar_bullish and price_above_mas):
        return None, flags

    if category == CATEGORY_BLUECHIP:
        rsi_lo, rsi_hi = BLUECHIP_RSI_TIER1
        vol_min = BLUECHIP_VOL_TIER1
        rsi_tier2_max = BLUECHIP_RSI_TIER2_MAX
    else:
        rsi_lo, rsi_hi = MIDCAP_RSI_TIER1
        vol_min = MIDCAP_VOL_TIER1
        rsi_tier2_max = MIDCAP_RSI_TIER2_MAX

    if rsi_lo <= rsi <= rsi_hi and vol_ratio >= vol_min:
        return TIER_1, flags

    if rsi_lo <= rsi <= rsi_tier2_max and vol_ratio < vol_min:
        flags.append(FLAG_NEEDS_VOLUME)
        return TIER_2, flags

    return None, flags


def analyze_ticker(ticker: str, category: str | None = None) -> dict[str, Any]:
    code = normalize_ticker(ticker)
    resolved = category or ticker_category(code)
    frame = fetch_ohlcv(code)
    snapshot = compute_indicators(frame, code, category=resolved)
    snapshot["category"] = resolved
    tier, flags = classify_tier(snapshot)
    snapshot["tier"] = tier
    snapshot["flags"] = flags
    snapshot["score"] = composite_score(snapshot)
    snapshot["low_liquidity"] = FLAG_LOW_LIQUIDITY in flags
    return snapshot


def _watchlist_pairs(
    tickers: list[str] | None = None,
) -> list[tuple[str, str]]:
    if tickers:
        return [(normalize_ticker(t), ticker_category(t)) for t in tickers]
    groups = load_watchlist_groups()
    pairs: list[tuple[str, str]] = []
    for ticker in groups[WATCHLIST_BLUECHIP_KEY]:
        pairs.append((ticker, CATEGORY_BLUECHIP))
    for ticker in groups[WATCHLIST_MIDCAP_KEY]:
        pairs.append((ticker, CATEGORY_MIDCAP))
    return pairs


def screen_watchlist(
    tickers: list[str] | None = None,
    max_candidates: int = MAX_GEMINI_CANDIDATES,
) -> dict[str, Any]:
    pairs = _watchlist_pairs(tickers)
    analyzed: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    excluded_liquidity: list[dict[str, Any]] = []

    for i, (ticker, category) in enumerate(pairs):
        try:
            snapshot = analyze_ticker(ticker, category=category)
            analyzed.append(snapshot)
            logger.info(
                "%s [%s] close=%.2f tx_bn=%.2f ma10=%.2f ma20=%.2f rsi=%.2f "
                "sar=%.2f vol_ratio=%.2f tier=%s flags=%s",
                ticker,
                category,
                snapshot["close"],
                snapshot["tx_value_bn"],
                snapshot["ma10"],
                snapshot["ma20"],
                snapshot["rsi14"],
                snapshot["sar_value"],
                snapshot["vol_ratio"],
                snapshot["tier"],
                ",".join(snapshot.get("flags") or []) or "-",
            )
            if snapshot.get("low_liquidity"):
                excluded_liquidity.append(snapshot)
        except Exception as exc:  # noqa: BLE001
            logger.error("Lewati %s: %s", ticker, exc)
            failed.append({"ticker": ticker, "error": str(exc)})
        if i < len(pairs) - 1:
            pause_between_requests()

    candidates = [
        row
        for row in analyzed
        if row.get("tier") in (TIER_1, TIER_2) and not row.get("low_liquidity")
    ]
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
        "excluded_liquidity": excluded_liquidity,
    }
