"""Gemini technical analyst using the official google-genai SDK."""

from __future__ import annotations

import html
import logging
from typing import Any

from src.config import GEMINI_API_KEY, GEMINI_MODEL, gemini_configured
from src.telegram_notifier import sanitize_telegram_html

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = """
Anda adalah analis teknikal BEI yang objektif dan disiplin risiko.
Jangan memakai bahasa hype. Pahami fraksi harga IDX dan likuiditas saham.
Gunakan hanya data yang diberikan. Jangan mengarang angka.
Keluarkan HTML Telegram saja: <b>, <i>, dan <code>. Jangan pakai Markdown.
Jangan pakai tag lain seperti <br>, <p>, <ul>, <li>, <div>, atau tag kosong <>.
Jangan tulis karakter <, >, atau & secara mentah di luar tag. Untuk perbandingan
tulis kata "di bawah" atau "di atas", misalnya "vol ratio di bawah 1.2",
bukan "vol ratio < 1.2".
Untuk setiap kandidat tulis:
1. Ticker, close, % perubahan, tier sinyal
2. Bacaan singkat SAR, MA10/MA20, RSI, volume
3. Rencana trading: entry (buy on breakout atau buy on weakness dekat MA),
   resistansi terdekat sebagai TP, stop ketat dari SAR atau MA20, perkiraan R:R
4. Catatan risiko jika vol_ratio di bawah 1.2, RSI mendekati 70, atau upper_shadow_ratio tinggi
Akhiri dengan catatan bahwa keputusan final tetap perlu cek Bid-Offer dan
Broker Summary di Stockbit.
""".strip()


class GeminiUnavailable(RuntimeError):
    """Raised when AI analysis was requested but Gemini cannot run."""


def _fmt(value: Any, digits: int = 2) -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def candidate_block(row: dict[str, Any]) -> str:
    flags = ", ".join(row.get("flags") or []) or "-"
    return (
        f"Ticker: {row.get('ticker')}\n"
        f"Tanggal: {row.get('date')}\n"
        f"Close: {_fmt(row.get('close'))} ({_fmt(row.get('pct_change'))}%)\n"
        f"Tier: {row.get('tier') or 'N/A'} | Flags: {flags}\n"
        f"MA10: {_fmt(row.get('ma10'))} | MA20: {_fmt(row.get('ma20'))} | "
        f"Status MA: {row.get('ma_status')}\n"
        f"SAR: {_fmt(row.get('sar_value'))} | SAR bullish: {row.get('sar_bullish')} | "
        f"SAR baru flip: {row.get('sar_just_flipped')}\n"
        f"RSI14: {_fmt(row.get('rsi14'))} | Vol ratio: {_fmt(row.get('vol_ratio'))}\n"
        f"High 20d: {_fmt(row.get('high_20d'))} | Low 20d: {_fmt(row.get('low_20d'))}\n"
        f"Upper shadow ratio: {_fmt(row.get('upper_shadow_ratio'), 3)}\n"
        f"Score: {_fmt(row.get('score'))}"
    )


def build_prompt(candidates: list[dict[str, Any]]) -> str:
    blocks = "\n\n".join(candidate_block(row) for row in candidates)
    return (
        "Analisis kandidat saham IDX berikut. Gunakan angka yang diberikan.\n\n"
        f"{blocks}"
    )


def analyze_candidates(candidates: list[dict[str, Any]]) -> str:
    if not candidates:
        return "<i>Tidak ada kandidat untuk dianalisis.</i>"
    if not gemini_configured():
        raise GeminiUnavailable("GEMINI_API_KEY tidak diset")

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = build_prompt(candidates)
    logger.info("Memanggil Gemini %s untuk %s kandidat", GEMINI_MODEL, len(candidates))
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.3,
        ),
    )
    text = (getattr(response, "text", None) or "").strip()
    if not text:
        raise RuntimeError("Gemini mengembalikan respons kosong")
    return sanitize_telegram_html(text)


def fallback_html(candidates: list[dict[str, Any]], reason: str) -> str:
    lines = [
        "<b>Analisis AI dilewati</b>",
        f"<i>{html.escape(reason)}</i>",
        "",
    ]
    for row in candidates:
        ticker = html.escape(str(row.get("ticker")))
        lines.append(
            f"<b>{ticker}</b> close <code>{_fmt(row.get('close'))}</code> "
            f"RSI <code>{_fmt(row.get('rsi14'))}</code> "
            f"SAR <code>{_fmt(row.get('sar_value'))}</code> "
            f"vol_ratio <code>{_fmt(row.get('vol_ratio'))}</code>"
        )
    lines.append("")
    lines.append(
        "<i>Keputusan final tetap perlu cek Bid-Offer dan Broker Summary di Stockbit.</i>"
    )
    return sanitize_telegram_html("\n".join(lines))
