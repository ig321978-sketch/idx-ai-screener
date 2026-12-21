"""Gemini technical + sentiment analyst using the official google-genai SDK."""

from __future__ import annotations

import html
import logging
import re
from typing import Any

from src.config import (
    CATEGORY_BLUECHIP,
    CATEGORY_MIDCAP,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    category_label,
    gemini_configured,
)
from src.telegram_notifier import sanitize_telegram_html

logger = logging.getLogger(__name__)

REC_BUY_CLOSE = "BUY ON CLOSE"
REC_BUY_WEAKNESS = "BUY ON WEAKNESS"
REC_WAIT = "WAIT & SEE"
REC_AVOID = "HINDARI"
RECOMMENDATIONS = (REC_BUY_CLOSE, REC_BUY_WEAKNESS, REC_WAIT, REC_AVOID)

SENTIMENT_POS = "Positif"
SENTIMENT_NEU = "Netral"
SENTIMENT_NEG = "Negatif"
NO_NEWS_SENTENCE = (
    "Tidak ada berita relevan dari Google News dalam 5 hari terakhir."
)

FLAG_NEEDS_VOLUME = "NEEDS_VOLUME_CONFIRMATION"
FLAG_LOW_LIQUIDITY = "LOW_LIQUIDITY"
TIER_1 = 1
TIER_2 = 2
MA_BEARISH = "BEARISH"
MA_CONSOLIDATION = "CONSOLIDATION"

NEGATIVE_NEWS_RE = re.compile(
    r"suspensi|suspension|suspend|delisting|pailit|gagal bayar|default|"
    r"gugatan|lawsuit|somasi|pkpu|rugi besar|kerugian besar",
    re.IGNORECASE,
)

SYSTEM_INSTRUCTION = """
Anda adalah analis teknikal dan sentimen BEI yang objektif dan disiplin risiko.
Jangan memakai bahasa hype. Pahami fraksi harga IDX dan likuiditas saham.
Gunakan hanya data yang diberikan. Jangan mengarang angka, harga, atau berita.
Keluarkan HTML Telegram saja: <b>, <i>, dan <code>. Jangan pakai Markdown.
Jangan pakai tag lain seperti <br>, <p>, <ul>, <li>, <div>, atau tag kosong <>.
Jangan tulis karakter <, >, atau & secara mentah di luar tag. Untuk perbandingan
tulis kata "di bawah" atau "di atas", misalnya "vol ratio di bawah 1.2",
bukan "vol ratio < 1.2".

Struktur laporan Telegram HTML:
1. Sentimen IHSG dalam 1-2 kalimat, berdasarkan berita IHSG yang diberikan.
2. Setiap kandidat:
   - nomor, ticker, [BLUE-CHIP] atau [LAPIS 2 - AGRESIF], close, % perubahan, tier
   - rekomendasi tepat salah satu: BUY ON CLOSE, BUY ON WEAKNESS, WAIT & SEE, HINDARI
   - sentimen berita: Positif, Netral, atau Negatif. Jika tidak ada berita, tulis
     persis: Tidak ada berita relevan dari Google News dalam 5 hari terakhir.
   - bacaan teknikal termasuk vol_ratio dan tx_value_bn
   - rencana trading: entry, TP1/TP2, stop dari SAR atau MA20, perkiraan R:R
   - catatan risiko jika volume tipis, upper shadow panjang, atau LOW_LIQUIDITY.
     Untuk midcap agresif, sarankan ukuran posisi lebih kecil.
3. Berita negatif kuat (suspensi, rugi besar, gagal bayar, gugatan) HARUS
   menurunkan rekomendasi ke WAIT & SEE atau HINDARI meskipun teknikal bullish.
4. Tutup dengan catatan cek Bid-Offer dan Broker Summary di Stockbit sebelum
   15:50 WIB pre-close.

Jika tidak ada kandidat, tetap tulis sentimen IHSG dan nyatakan tidak ada
sinyal valid hari ini.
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


def _news_items(row: dict[str, Any]) -> list[dict[str, str]]:
    news = row.get("news") or []
    if not isinstance(news, list):
        return []
    cleaned: list[dict[str, str]] = []
    for item in news:
        if isinstance(item, dict):
            cleaned.append(
                {
                    "title": str(item.get("title") or ""),
                    "source": str(item.get("source") or ""),
                    "pubDate": str(item.get("pubDate") or ""),
                }
            )
    return cleaned


def has_strong_negative_news(row: dict[str, Any]) -> bool:
    for item in _news_items(row):
        blob = f"{item.get('title', '')} {item.get('source', '')}"
        if NEGATIVE_NEWS_RE.search(blob):
            return True
    return False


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
    """Map supplied indicators and news to a recommendation plus a short reason.

    Uses only fields already on the candidate row. Does not invent prices.
    """
    if has_strong_negative_news(row):
        return REC_AVOID, "berita negatif kuat; downgrade meski teknikal mendukung"

    conflict = _weak_or_conflicting_reason(row)
    if conflict:
        return REC_AVOID, conflict

    flags = _flags(row)
    tier = _as_tier(row.get("tier"))
    vol_ratio = _as_float(row.get("vol_ratio"))
    vol_text = _fmt(vol_ratio) if vol_ratio is not None else "n/a"
    category = str(row.get("category") or CATEGORY_MIDCAP)
    vol_min = 1.2 if category == CATEGORY_BLUECHIP else 1.5
    needs_volume = FLAG_NEEDS_VOLUME in flags or (
        vol_ratio is not None and vol_ratio < vol_min
    )
    upper_shadow = _as_float(row.get("upper_shadow_ratio")) or 0.0
    low_liquidity = FLAG_LOW_LIQUIDITY in flags or bool(row.get("low_liquidity"))

    if low_liquidity:
        return REC_WAIT, "likuiditas di bawah ambang; tunggu konfirmasi"

    if tier == TIER_2 or needs_volume:
        return (
            REC_WAIT,
            f"volume belum konfirmasi (vol_ratio {vol_text})",
        )

    if upper_shadow >= 0.45:
        return REC_BUY_WEAKNESS, "upper shadow panjang; lebih aman beli saat pelemahan"

    close = _as_float(row.get("close"))
    ma10 = _as_float(row.get("ma10"))
    if close is not None and ma10 is not None and close > ma10 * 1.04:
        return REC_BUY_WEAKNESS, "harga sudah menjauh dari MA10; tunggu pullback"

    if tier == TIER_1 or tier is None:
        setup = "Tier 1" if tier == TIER_1 else "setup kuat"
        return (
            REC_BUY_CLOSE,
            f"{setup} dengan konfirmasi volume (vol_ratio {vol_text})",
        )

    return REC_WAIT, "struktur atau tier belum mendukung aksi beli"


def news_sentiment_fallback(row: dict[str, Any]) -> str:
    items = _news_items(row)
    if not items:
        return NO_NEWS_SENTENCE
    if has_strong_negative_news(row):
        return SENTIMENT_NEG
    return SENTIMENT_NEU


def _news_block(items: list[dict[str, str]]) -> str:
    if not items:
        return NO_NEWS_SENTENCE
    lines = []
    for item in items:
        lines.append(
            f"- {item.get('title') or '-'} | {item.get('source') or '-'} | "
            f"{item.get('pubDate') or '-'}"
        )
    return "\n".join(lines)


def candidate_block(row: dict[str, Any]) -> str:
    flags = ", ".join(_flags(row)) or "-"
    label, reason = recommend_action(row)
    category = str(row.get("category") or CATEGORY_MIDCAP)
    return (
        f"Ticker: {row.get('ticker')}\n"
        f"Kategori: {category} {category_label(category)}\n"
        f"Tanggal: {row.get('date')}\n"
        f"Close: {_fmt(row.get('close'))} ({_fmt(row.get('pct_change'))}%)\n"
        f"Tier: {row.get('tier') or 'N/A'} | Flags: {flags}\n"
        f"MA10: {_fmt(row.get('ma10'))} | MA20: {_fmt(row.get('ma20'))} | "
        f"Status MA: {row.get('ma_status')}\n"
        f"SAR: {_fmt(row.get('sar_value'))} | SAR bullish: {row.get('sar_bullish')} | "
        f"SAR baru flip: {row.get('sar_just_flipped')}\n"
        f"RSI14: {_fmt(row.get('rsi14'))} | Vol ratio: {_fmt(row.get('vol_ratio'))}\n"
        f"Nilai transaksi: {_fmt(row.get('tx_value_bn'))} miliar IDR\n"
        f"High 20d: {_fmt(row.get('high_20d'))} | Low 20d: {_fmt(row.get('low_20d'))}\n"
        f"Upper shadow ratio: {_fmt(row.get('upper_shadow_ratio'), 3)}\n"
        f"Score: {_fmt(row.get('score'))}\n"
        f"Rekomendasi acuan: {label} — {reason}\n"
        f"Berita 5 hari:\n{_news_block(_news_items(row))}"
    )


def build_prompt(
    candidates: list[dict[str, Any]],
    ihsg_news: list[dict[str, str]] | None = None,
) -> str:
    ihsg_block = _news_block(ihsg_news or [])
    if not candidates:
        return (
            "Tidak ada kandidat yang lolos filter hari ini.\n"
            "Tulis sentimen IHSG 1-2 kalimat dari berita berikut, lalu nyatakan "
            "tidak ada sinyal valid hari ini.\n\n"
            f"Berita IHSG:\n{ihsg_block}"
        )
    blocks = "\n\n".join(candidate_block(row) for row in candidates)
    return (
        "Analisis IHSG dan kandidat saham IDX berikut. Gunakan angka dan berita "
        "yang diberikan. Jangan mengarang harga atau judul berita.\n"
        "Setiap kandidat harus memakai tepat satu rekomendasi: "
        "BUY ON CLOSE, BUY ON WEAKNESS, WAIT & SEE, atau HINDARI.\n"
        "Berita negatif kuat harus menurunkan rekomendasi ke WAIT & SEE atau HINDARI.\n\n"
        f"Berita IHSG:\n{ihsg_block}\n\n"
        f"{blocks}"
    )


def _generate(prompt: str) -> str:
    if not gemini_configured():
        raise GeminiUnavailable("GEMINI_API_KEY tidak diset")

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=GEMINI_API_KEY)
    logger.info("Memanggil Gemini %s", GEMINI_MODEL)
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


def analyze_candidates(
    candidates: list[dict[str, Any]],
    ihsg_news: list[dict[str, str]] | None = None,
) -> str:
    if not gemini_configured():
        raise GeminiUnavailable("GEMINI_API_KEY tidak diset")
    prompt = build_prompt(candidates, ihsg_news=ihsg_news)
    logger.info(
        "Memanggil Gemini %s untuk %s kandidat", GEMINI_MODEL, len(candidates)
    )
    return _generate(prompt)


def _ihsg_fallback_lines(ihsg_news: list[dict[str, str]] | None) -> list[str]:
    lines = ["<b>Sentimen IHSG</b>"]
    items = ihsg_news or []
    if not items:
        lines.append("<i>Tidak ada berita IHSG dari Google News.</i>")
        return lines
    for item in items:
        title = html.escape(str(item.get("title") or ""))
        source = html.escape(str(item.get("source") or "-"))
        lines.append(f"• {title} <i>({source})</i>")
    return lines


def fallback_html(
    candidates: list[dict[str, Any]],
    reason: str,
    ihsg_news: list[dict[str, str]] | None = None,
) -> str:
    lines = [
        "<b>IDX AI Screener</b>",
        "<b>Analisis AI dilewati</b>",
        f"<i>{html.escape(reason)}</i>",
        "",
    ]
    lines.extend(_ihsg_fallback_lines(ihsg_news))
    lines.append("")

    if not candidates:
        lines.append("<b>Tidak ada sinyal valid hari ini.</b>")
        lines.append("")
        lines.append(
            "<i>Cek Bid-Offer dan Broker Summary di Stockbit sebelum 15:50 WIB pre-close.</i>"
        )
        return sanitize_telegram_html("\n".join(lines))

    for index, row in enumerate(candidates, start=1):
        ticker = html.escape(str(row.get("ticker")))
        category = str(row.get("category") or CATEGORY_MIDCAP)
        rec, rec_reason = recommend_action(row)
        sentiment = news_sentiment_fallback(row)
        flags = _flags(row)
        lines.append(
            f"<b>{index}. {ticker}</b> {html.escape(category_label(category))} "
            f"close <code>{_fmt(row.get('close'))}</code> "
            f"(<code>{_fmt(row.get('pct_change'))}%</code>) "
            f"Tier <code>{row.get('tier') or 'N/A'}</code>"
        )
        lines.append(f"<b>{html.escape(rec)}</b> — {html.escape(rec_reason)}")
        lines.append(f"Sentimen berita: {html.escape(sentiment)}")
        if _news_items(row) and sentiment != NO_NEWS_SENTENCE:
            for item in _news_items(row):
                title = html.escape(str(item.get("title") or ""))
                source = html.escape(str(item.get("source") or "-"))
                lines.append(f"• {title} <i>({source})</i>")
        lines.append(
            f"Teknikal: RSI <code>{_fmt(row.get('rsi14'))}</code> "
            f"SAR <code>{_fmt(row.get('sar_value'))}</code> "
            f"vol_ratio <code>{_fmt(row.get('vol_ratio'))}</code> "
            f"tx_value_bn <code>{_fmt(row.get('tx_value_bn'))}</code>"
        )
        stop = row.get("sar_value") if row.get("sar_bullish") else row.get("ma20")
        lines.append(
            f"Rencana: entry dekat close/MA10 <code>{_fmt(row.get('ma10'))}</code>, "
            f"TP1 <code>{_fmt(row.get('high_20d'))}</code>, "
            f"stop SAR/MA20 <code>{_fmt(stop)}</code>."
        )
        risk_notes: list[str] = []
        if FLAG_NEEDS_VOLUME in flags:
            risk_notes.append("volume tipis / belum konfirmasi")
        if (_as_float(row.get("upper_shadow_ratio")) or 0) >= 0.45:
            risk_notes.append("upper shadow panjang")
        if FLAG_LOW_LIQUIDITY in flags or row.get("low_liquidity"):
            risk_notes.append("LOW_LIQUIDITY")
        if category == CATEGORY_MIDCAP:
            risk_notes.append("midcap: pakai ukuran posisi lebih kecil")
        if risk_notes:
            lines.append("Risiko: " + html.escape("; ".join(risk_notes)))
        lines.append("")

    lines.append(
        "<i>Cek Bid-Offer dan Broker Summary di Stockbit sebelum 15:50 WIB pre-close.</i>"
    )
    return sanitize_telegram_html("\n".join(lines))
