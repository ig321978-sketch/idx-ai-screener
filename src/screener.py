"""Watchlist screening for 1-5 day short-term momentum candidates."""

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
    MA_EMA_GOLDEN_CROSS,
    MA_MOMENTUM_ALIGNED,
    compute_indicators,
)

logger = logging.getLogger(__name__)

TIER_1 = 1
TIER_2 = 2
FLAG_NEEDS_VOLUME = "NEEDS_VOLUME_CONFIRMATION"
FLAG_LOW_LIQUIDITY = "LOW_LIQUIDITY"
FLAG_OVEREXTENDED = "OVEREXTENDED"
FLAG_WEAK_CLOSE = "WEAK_CLOSE"
FLAG_HIGH_UPPER_SHADOW = "HIGH_UPPER_SHADOW"

CLOSE_STRENGTH_MIN = 0.65
HIGH_UPPER_SHADOW_MIN = 0.40
VOL_RATIO_CAP = 3.0
BONUS_TIER_1 = 2.0
BONUS_SAR_FLIP = 1.0
BONUS_EMA_GOLDEN_CROSS = 1.5
BONUS_MOMENTUM_ALIGNED = 1.0
BONUS_BREAKOUT_MA = 0.7

BLUECHIP_PCT = (1.0, 7.0)
BLUECHIP_DIST_MAX = 5.0
BLUECHIP_RSI = (50.0, 70.0)
BLUECHIP_VOL_TIER1 = 1.3
MIDCAP_PCT = (1.5, 10.0)
MIDCAP_DIST_MAX = 7.0
MIDCAP_RSI = (52.0, 74.0)
MIDCAP_VOL_TIER1 = 1.5


def _category_limits(category: str) -> dict[str, Any]:
    if category == CATEGORY_BLUECHIP:
        return {
            "pct": BLUECHIP_PCT,
            "dist_max": BLUECHIP_DIST_MAX,
            "rsi": BLUECHIP_RSI,
            "vol_tier1": BLUECHIP_VOL_TIER1,
        }
    return {
        "pct": MIDCAP_PCT,
        "dist_max": MIDCAP_DIST_MAX,
        "rsi": MIDCAP_RSI,
        "vol_tier1": MIDCAP_VOL_TIER1,
    }


def composite_score(snapshot: dict[str, Any]) -> float:
    """Score = tier + capped vol_ratio_10 + close_strength + SAR flip + EMA status."""
    score = min(float(snapshot.get("vol_ratio_10") or 0.0), VOL_RATIO_CAP)
    score += float(snapshot.get("close_strength") or 0.0)
    if snapshot.get("tier") == TIER_1:
        score += BONUS_TIER_1
    if snapshot.get("sar_just_flipped"):
        score += BONUS_SAR_FLIP
    status = snapshot.get("ma_status")
    if status == MA_EMA_GOLDEN_CROSS:
        score += BONUS_EMA_GOLDEN_CROSS
    elif status == MA_MOMENTUM_ALIGNED:
        score += BONUS_MOMENTUM_ALIGNED
    elif status == MA_BREAKOUT_MA:
        score += BONUS_BREAKOUT_MA
    return score


def _liquidity_ok(snapshot: dict[str, Any]) -> bool:
    category = snapshot.get("category") or CATEGORY_MIDCAP
    tx_value = float(snapshot.get("tx_value_idr") or 0.0)
    return tx_value >= liquidity_threshold_idr(category)


def risk_flags(snapshot: dict[str, Any]) -> list[str]:
    """Manual-analysis risk flags. Auto scan still eliminates failed names."""
    flags: list[str] = []
    category = snapshot.get("category") or CATEGORY_MIDCAP
    limits = _category_limits(category)
    if not _liquidity_ok(snapshot):
        flags.append(FLAG_LOW_LIQUIDITY)
    dist = float(snapshot.get("dist_from_ema5_pct") or 0.0)
    if dist > limits["dist_max"]:
        flags.append(FLAG_OVEREXTENDED)
    strength = float(snapshot.get("close_strength") or 0.0)
    if strength < CLOSE_STRENGTH_MIN:
        flags.append(FLAG_WEAK_CLOSE)
    shadow = float(snapshot.get("upper_shadow_ratio") or 0.0)
    if shadow >= HIGH_UPPER_SHADOW_MIN:
        flags.append(FLAG_HIGH_UPPER_SHADOW)
    return flags


def _base_structure_ok(snapshot: dict[str, Any]) -> bool:
    close = float(snapshot["close"])
    ema5 = float(snapshot["ema5"])
    ema10 = float(snapshot["ema10"])
    ma20 = float(snapshot["ma20"])
    status = snapshot.get("ma_status")
    ema_ok = ema5 > ema10 or status == MA_EMA_GOLDEN_CROSS
    return (
        bool(snapshot.get("sar_bullish"))
        and close > ma20
        and close > ema5
        and ema_ok
        and float(snapshot.get("close_strength") or 0.0) >= CLOSE_STRENGTH_MIN
    )


def classify_tier(snapshot: dict[str, Any]) -> tuple[int | None, list[str]]:
    """Auto-screen tier. Failures return None so the name is eliminated."""
    flags = risk_flags(snapshot)
    category = snapshot.get("category") or CATEGORY_MIDCAP
    limits = _category_limits(category)

    if not _liquidity_ok(snapshot):
        return None, flags
    if not _base_structure_ok(snapshot):
        return None, flags

    pct = float(snapshot.get("pct_change") or 0.0)
    dist = float(snapshot.get("dist_from_ema5_pct") or 0.0)
    rsi = float(snapshot.get("rsi14") or 0.0)
    vol_ratio = float(snapshot.get("vol_ratio_10") or 0.0)
    pct_lo, pct_hi = limits["pct"]
    rsi_lo, rsi_hi = limits["rsi"]

    if not (pct_lo <= pct <= pct_hi):
        return None, flags
    if dist > limits["dist_max"]:
        return None, flags
    if not (rsi_lo <= rsi <= rsi_hi):
        return None, flags

    if vol_ratio >= limits["vol_tier1"]:
        return TIER_1, flags
    flags.append(FLAG_NEEDS_VOLUME)
    return TIER_2, flags


def analyze_ticker(ticker: str, category: str | None = None) -> dict[str, Any]:
    code = normalize_ticker(ticker)
    resolved = category or ticker_category(code)
    frame = fetch_ohlcv(code)
    snapshot = compute_indicators(frame, code, category=resolved)
    snapshot["category"] = resolved
    tier, flags = classify_tier(snapshot)
    snapshot["tier"] = tier
    snapshot["flags"] = flags
    snapshot["risk_flags"] = [flag for flag in flags if flag != FLAG_NEEDS_VOLUME]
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
                "%s [%s] close=%.2f pct=%.2f ema5=%.2f ema10=%.2f ma20=%.2f "
                "rsi=%.2f sar=%.2f vol_ratio_10=%.2f strength=%.2f tier=%s flags=%s",
                ticker,
                category,
                snapshot["close"],
                snapshot["pct_change"],
                snapshot["ema5"],
                snapshot["ema10"],
                snapshot["ma20"],
                snapshot["rsi14"],
                snapshot["sar_value"],
                snapshot["vol_ratio_10"],
                snapshot["close_strength"],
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
