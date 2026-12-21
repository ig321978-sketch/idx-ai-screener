"""Gemini technical analyst using the official google-genai SDK."""

from __future__ import annotations

import html
import logging
from typing import Any

from src.config import GEMINI_API_KEY, GEMINI_MODEL, gemini_configured
from src.telegram_notifier import sanitize_telegram_html

logger = logging.getLogger(__name__)

ACTION_BELI = "Beli"
ACTION_TUNGGU = "Tunggu"
ACTION_LEWATI = "Lewati"
ACTION_LABELS = (ACTION_BELI, ACTION_TUNGGU, ACTION_LEWATI)

FLAG_NEEDS_VOLUME = "NEEDS_VOLUME_CONFIRMATION"
VOL_CONFIRMATION = 1.2
TIER_1 = 1
TIER_2 = 2
MA_BEARISH = "BEARISH"
MA_CONSOLIDATION = "CONSOLIDATION"

SYSTEM_INSTRUCTION = """
Anda adalah analis teknikal BEI yang objektif dan disiplin risiko.
Jangan memakai bahasa hype. Pahami fraksi harga IDX dan likuiditas saham.
Gunakan hanya data yang diberikan. Jangan mengarang angka atau harga.
Keluarkan HTML Telegram saja: <b>, <i>, dan <code>. Jangan pakai Markdown.
Jangan pakai tag lain seperti <br>, <p>, <ul>, <li>, <div>, atau tag kosong <>.
Jangan tulis karakter <, >, atau & secara mentah di luar tag. Untuk perbandingan
tulis kata "di bawah" atau "di atas", misalnya "vol ratio di bawah 1.2",
bukan "vol ratio < 1.2".
Setiap bagian kandidat HARUS diawali tepat dengan satu label aksi:
<b>Beli</b>, <b>Tunggu</b>, atau <b>Lewati</b>, lalu alasan singkat.
Aturan label mengikuti indikator yang diberikan:
- Tier 1 dengan konfirmasi volume (vol_ratio minimal 1.2) boleh Beli jika SAR
  bullish dan harga di atas MA10 serta MA20.
- Tier 2 atau flag NEEDS_VOLUME_CONFIRMATION harus Tunggu, kecuali data jelas
  menunjukkan struktur lemah atau saling bertentangan.
- Struktur lemah atau saling bertentangan (SAR tidak bullish, harga tidak di atas
  MA10 dan MA20, status MA BEARISH atau CONSOLIDATION, atau sinyal yang saling
  menolak) harus Lewati.
Ikuti Label acuan pada data kandidat, kecuali angka yang diberikan jelas
menuntut label lain menurut aturan di atas.
Setelah label, untuk setiap kandidat tulis:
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


def _as_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    return number


def _as_tier(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _flags(row: dict[str, Any]) -> list[str]:
    flags = row.get("flags") or []
    if isinstance(flags, str):
        return [flags]
    return [str(item) for item in flags]


def _weak_or_conflicting_reason(row: dict[str, Any]) -> str | None:
    """Return a skip reason when SAR, MA, or price structure is weak or mixed."""
    sar_bullish = bool(row.get("sar_bullish"))
    ma_status = str(row.get("ma_status") or "")
    close = _as_float(row.get("close"))
    ma10 = _as_float(row.get("ma10"))
    ma20 = _as_float(row.get("ma20"))

    price_above_mas = (
        close is not None
        and ma10 is not None
        and ma20 is not None
        and close > ma10
        and close > ma20
    )

    if not sar_bullish and price_above_mas:
        return "struktur bertentangan: harga di atas MA tetapi SAR tidak bullish"
    if sar_bullish and not price_above_mas:
        return "struktur bertentangan: SAR bullish tetapi harga tidak di atas MA10 dan MA20"
    if not sar_bullish:
        return "struktur lemah: SAR tidak bullish"
    if not price_above_mas:
        return "struktur lemah: harga tidak di atas MA10 dan MA20"
    if ma_status == MA_BEARISH:
        return "struktur lemah: status MA BEARISH"
    if ma_status == MA_CONSOLIDATION:
        return "struktur lemah: status MA CONSOLIDATION"
    return None


def recommend_action(row: dict[str, Any]) -> tuple[str, str]:
    """Map supplied indicators to Beli, Tunggu, or Lewati plus a short reason.

    Uses only fields already on the candidate row. Does not invent prices.
    """
    conflict = _weak_or_conflicting_reason(row)
    if conflict:
        return ACTION_LEWATI, conflict

    flags = _flags(row)
    tier = _as_tier(row.get("tier"))
    vol_ratio = _as_float(row.get("vol_ratio"))
    vol_text = _fmt(vol_ratio) if vol_ratio is not None else "n/a"
    needs_volume = FLAG_NEEDS_VOLUME in flags or (
        vol_ratio is not None and vol_ratio < VOL_CONFIRMATION
    )

    if tier == TIER_2 or FLAG_NEEDS_VOLUME in flags or needs_volume:
        if FLAG_NEEDS_VOLUME in flags or (vol_ratio is not None and vol_ratio < VOL_CONFIRMATION):
            return (
                ACTION_TUNGGU,
                f"volume belum konfirmasi (vol_ratio {vol_text} di bawah 1.2)",
            )
        return ACTION_TUNGGU, "Tier 2, tunggu konfirmasi lanjutan"

    volume_confirmed = vol_ratio is not None and vol_ratio >= VOL_CONFIRMATION
    if volume_confirmed and (tier == TIER_1 or tier is None):
        setup = "Tier 1" if tier == TIER_1 else "setup kuat"
        return (
            ACTION_BELI,
            f"{setup} dengan konfirmasi volume (vol_ratio {vol_text})",
        )

    return ACTION_LEWATI, "struktur atau tier tidak mendukung aksi beli"


def candidate_block(row: dict[str, Any]) -> str:
    flags = ", ".join(_flags(row)) or "-"
    label, reason = recommend_action(row)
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
        f"Score: {_fmt(row.get('score'))}\n"
        f"Label acuan: {label} — {reason}"
    )


def build_prompt(candidates: list[dict[str, Any]]) -> str:
    blocks = "\n\n".join(candidate_block(row) for row in candidates)
    return (
        "Analisis kandidat saham IDX berikut. Gunakan angka yang diberikan. "
        "Jangan mengarang harga.\n"
        "Setiap bagian kandidat harus diawali tepat dengan satu label aksi: "
        "Beli, Tunggu, atau Lewati, plus alasan singkat. "
        "Tier 1 dengan konfirmasi volume boleh Beli. "
        "Tier 2 atau NEEDS_VOLUME_CONFIRMATION harus Tunggu kecuali data jelas "
        "bertentangan. Struktur lemah atau saling bertentangan harus Lewati.\n\n"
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
        label, action_reason = recommend_action(row)
        lines.append(f"<b>{html.escape(label)}</b> — {html.escape(action_reason)}")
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
