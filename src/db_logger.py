"""Optional Supabase logger for stock_signals."""

from __future__ import annotations

import logging
from typing import Any

from src.ai_analyst import recommend_action
from src.config import SUPABASE_KEY, SUPABASE_URL, supabase_configured

logger = logging.getLogger(__name__)


def _client():
    from supabase import create_client

    return create_client(SUPABASE_URL, SUPABASE_KEY)


def log_signals(rows: list[dict[str, Any]], ai_summary: str | None = None) -> int:
    """Upsert one row per signal_date + ticker. No-op if Supabase is unset."""
    if not supabase_configured():
        logger.info("Supabase tidak dikonfigurasi; lewati pencatatan")
        return 0
    if not rows:
        return 0

    payload = []
    for row in rows:
        recommendation, _reason = recommend_action(row)
        payload.append(
            {
                "signal_date": row.get("date"),
                "ticker": row.get("ticker"),
                "category": row.get("category"),
                "tier": row.get("tier"),
                "close_price": row.get("close"),
                "pct_change": row.get("pct_change"),
                "ema5": row.get("ema5"),
                "ema10": row.get("ema10"),
                "ma20": row.get("ma20"),
                "sar_value": row.get("sar_value"),
                "rsi14": row.get("rsi14"),
                "close_strength_pct": row.get("close_strength_pct"),
                "vol_ratio_10": row.get("vol_ratio_10"),
                "tx_value_bn": row.get("tx_value_bn"),
                "ai_recommendation": recommendation,
                "ai_summary": ai_summary,
            }
        )

    try:
        client = _client()
        client.table("stock_signals").upsert(
            payload, on_conflict="signal_date,ticker"
        ).execute()
        logger.info("Upsert %s baris ke stock_signals", len(payload))
        return len(payload)
    except Exception as exc:  # noqa: BLE001
        logger.error("Gagal menulis Supabase: %s", exc)
        return 0
