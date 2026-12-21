"""Gemini short-term momentum analyst using the official google-genai SDK."""

from __future__ import annotations

import html
import logging
import re
from typing import Any

from src.config import (
    CATEGORY_BLUECHIP,
    CATEGORY_MIDCAP,
    GEMINI_API_KEY,
    GEMINI_FALLBACK_MODEL,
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
    "Tidak ada katalis berita signifikan dalam 5 hari terakhir; "
    "pergerakan murni teknikal."
)

FLAG_NEEDS_VOLUME = "NEEDS_VOLUME_CONFIRMATION"
FLAG_LOW_LIQUIDITY = "LOW_LIQUIDITY"
FLAG_OVEREXTENDED = "OVEREXTENDED"
FLAG_WEAK_CLOSE = "WEAK_CLOSE"
FLAG_HIGH_UPPER_SHADOW = "HIGH_UPPER_SHADOW"
TIER_1 = 1
TIER_2 = 2
MA_BEARISH = "BEARISH"
MA_CONSOLIDATION = "CONSOLIDATION"
MA_EMA_GOLDEN_CROSS = "EMA_GOLDEN_CROSS"
CLOSE_STRENGTH_MIN = 0.65
HIGH_UPPER_SHADOW_MIN = 0.40

NEGATIVE_NEWS_RE = re.compile(
    r"suspensi|suspension|suspend|delisting|pailit|gagal bayar|default|"
    r"gugatan|lawsuit|somasi|pkpu|rugi besar|kerugian besar",
    re.IGNORECASE,
)

SYSTEM_INSTRUCTION = """
Anda adalah analis Short-Term Momentum & BSJP untuk saham BEI/IDX.
Horizon holding 1-5 hari bursa. Anti-FOMO: jangan kejar harga yang sudah
overextended. Pahami fraksi harga IDX dan likuiditas. Jangan memakai bahasa hype.
Gunakan hanya data yang diberikan. Jangan mengarang angka, harga, atau berita.
Keluarkan HTML Telegram saja: <b>, <i>, dan <code>. Jangan pakai Markdown.
Jangan pakai tag lain seperti <br>, <p>, <ul>, <li>, <div>, atau tag kosong <>.
Jangan tulis karakter <, >, atau & secara mentah di luar tag. Untuk perbandingan
tulis kata "di bawah" atau "di atas", misalnya "vol ratio di bawah 1.3",
bukan "vol ratio < 1.3".

Struktur laporan Telegram HTML:
1. Sentimen IHSG dalam 1-2 kalimat, berdasarkan berita IHSG yang diberikan.
2. Setiap kandidat:
   - nomor, ticker, [BLUE-CHIP] atau [LAPIS 2 - AGRESIF], close, % perubahan, tier
   - rekomendasi tepat salah satu: BUY ON CLOSE, BUY ON WEAKNESS, WAIT & SEE, HINDARI
   - sentimen berita: Positif, Netral, atau Negatif. Jika tidak ada berita, tulis
     persis: Tidak ada katalis berita signifikan dalam 5 hari terakhir; pergerakan murni teknikal.
   - bacaan teknikal: EMA5, EMA10, SMA20, SAR, RSI, ATR, close_strength,
     vol_ratio_10, tx_value_bn, jarak ke EMA5
   - rencana trading 1-5 hari:
     entry close 15:40-15:50 WIB atau pullback ke EMA5;
     TP1 1-2 hari, +3 sampai +5% atau high_5d;
     TP2 3-5 hari, +6 sampai +10% atau high_10d;
     stop ketat dari low hari ini, EMA5, atau maksimal -3% bluechip / -4% midcap.
     Jangan pakai SMA20 jika stop itu terlalu lebar.
     Sertakan perkiraan R:R dan time-stop hari 3-5 jika harga sideways.
   - catatan risiko jika volume tipis, close lemah, overextended, upper shadow
     panjang, atau LOW_LIQUIDITY. Untuk midcap agresif, sarankan ukuran posisi
     lebih kecil.
3. Berita negatif kuat (suspensi, rugi besar, gagal bayar, gugatan) HARUS
   menurunkan rekomendasi ke WAIT & SEE atau HINDARI meskipun teknikal bullish.
4. Tutup dengan catatan cek Bid-Offer dan Broker Summary di Stockbit sebelum
   15:50 WIB.

Jika tidak ada kandidat, tetap tulis sentimen IHSG dan nyatakan tidak ada
sinyal valid 1-5 hari hari ini.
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


def max_stop_pct(category: str) -> float:
    return 3.0 if category == CATEGORY_BLUECHIP else 4.0


def trading_plan(row: dict[str, Any]) -> dict[str, Any]:
    """Deterministic 1-5 day plan from supplied prices. Does not invent levels."""
    close = _as_float(row.get("close")) or 0.0
    low = _as_float(row.get("low")) or close
    ema5 = _as_float(row.get("ema5")) or close
    high_5d = _as_float(row.get("high_5d")) or close
    high_10d = _as_float(row.get("high_10d")) or close
    category = str(row.get("category") or CATEGORY_MIDCAP)
    stop_pct = max_stop_pct(category)
    floor = close * (1.0 - stop_pct / 100.0) if close else 0.0

    tight_levels = [level for level in (low, ema5) if 0 < level < close]
    if tight_levels:
        stop = max(tight_levels)
        if stop < floor:
            stop = floor
    else:
        stop = floor

    tp1_pct = close * 1.04
    tp2_pct = close * 1.08
    tp1 = high_5d if high_5d > close else tp1_pct
    if tp1 > close * 1.05:
        tp1 = close * 1.05
    if tp1 < close * 1.03:
        tp1 = close * 1.03
    tp2 = high_10d if high_10d > tp1 else tp2_pct
    if tp2 > close * 1.10:
        tp2 = close * 1.10
    if tp2 < close * 1.06:
        tp2 = close * 1.06

    risk = close - stop if close and stop < close else 0.0
    reward = tp1 - close if tp1 > close else 0.0
    rr = (reward / risk) if risk else 0.0
    return {
        "entry_close": close,
        "entry_pullback": ema5,
        "tp1": tp1,
        "tp2": tp2,
        "stop": stop,
        "stop_pct": stop_pct,
        "rr": rr,
    }


def _weak_or_conflicting_reason(row: dict[str, Any]) -> str | None:
    """Return a skip reason when SAR, EMA, or close structure is weak or mixed."""
    sar_bullish = bool(row.get("sar_bullish"))
    ma_status = str(row.get("ma_status") or "")
    close = _as_float(row.get("close"))
    ema5 = _as_float(row.get("ema5"))
    ema10 = _as_float(row.get("ema10"))
    ma20 = _as_float(row.get("ma20"))
    strength = _as_float(row.get("close_strength")) or 0.0

    price_ok = (
        close is not None
        and ema5 is not None
        and ma20 is not None
        and close > ema5
        and close > ma20
    )
    ema_ok = (
        ema5 is not None
        and ema10 is not None
        and (ema5 > ema10 or ma_status == MA_EMA_GOLDEN_CROSS)
    )

    if not sar_bullish and price_ok:
        return "struktur bertentangan: harga di atas EMA5/SMA20 tetapi SAR tidak bullish"
    if sar_bullish and not price_ok:
        return "struktur bertentangan: SAR bullish tetapi close tidak di atas EMA5 dan SMA20"
    if not sar_bullish:
        return "struktur lemah: SAR tidak bullish"
    if not price_ok:
        return "struktur lemah: close tidak di atas EMA5 dan SMA20"
    if not ema_ok:
        return "struktur lemah: EMA5 belum di atas EMA10"
    if strength < CLOSE_STRENGTH_MIN:
        return "close lemah: close_strength di bawah 0.65"
    if ma_status == MA_BEARISH:
        return "struktur lemah: status MA BEARISH"
    if ma_status == MA_CONSOLIDATION:
        return "struktur lemah: status MA CONSOLIDATION"
    return None


def recommend_action(row: dict[str, Any]) -> tuple[str, str]:
    """Map supplied indicators and news to a recommendation plus a short reason."""
    if has_strong_negative_news(row):
        return REC_AVOID, "berita negatif kuat; downgrade meski teknikal mendukung"

    conflict = _weak_or_conflicting_reason(row)
    if conflict:
        return REC_AVOID, conflict

    flags = _flags(row)
    tier = _as_tier(row.get("tier"))
    vol_ratio = _as_float(row.get("vol_ratio_10"))
    vol_text = _fmt(vol_ratio) if vol_ratio is not None else "n/a"
    category = str(row.get("category") or CATEGORY_MIDCAP)
    vol_min = 1.3 if category == CATEGORY_BLUECHIP else 1.5
    needs_volume = FLAG_NEEDS_VOLUME in flags or (
        vol_ratio is not None and vol_ratio < vol_min
    )
    upper_shadow = _as_float(row.get("upper_shadow_ratio")) or 0.0
    dist = _as_float(row.get("dist_from_ema5_pct")) or 0.0
    dist_max = 5.0 if category == CATEGORY_BLUECHIP else 7.0
    low_liquidity = FLAG_LOW_LIQUIDITY in flags or bool(row.get("low_liquidity"))

    if low_liquidity:
        return REC_WAIT, "likuiditas di bawah ambang; tunggu konfirmasi"

    if FLAG_OVEREXTENDED in flags or dist > dist_max:
        return REC_BUY_WEAKNESS, "harga overextended dari EMA5; tunggu pullback"

    if FLAG_WEAK_CLOSE in flags:
        return REC_WAIT, "close lemah; jangan kejar di pre-close"

    if FLAG_HIGH_UPPER_SHADOW in flags or upper_shadow >= HIGH_UPPER_SHADOW_MIN:
        return REC_BUY_WEAKNESS, "upper shadow panjang; lebih aman beli saat pelemahan"

    if tier == TIER_2 or needs_volume:
        return (
            REC_WAIT,
            f"volume belum konfirmasi (vol_ratio_10 {vol_text})",
        )

    if dist >= dist_max * 0.7:
        return REC_BUY_WEAKNESS, "harga sudah menjauh dari EMA5; tunggu pullback"

    if tier == TIER_1 or tier is None:
        setup = "Tier 1" if tier == TIER_1 else "setup momentum"
        return (
            REC_BUY_CLOSE,
            f"{setup} dengan konfirmasi volume (vol_ratio_10 {vol_text})",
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
    plan = trading_plan(row)
    category = str(row.get("category") or CATEGORY_MIDCAP)
    return (
        f"Ticker: {row.get('ticker')}\n"
        f"Kategori: {category} {category_label(category)}\n"
        f"Tanggal: {row.get('date')}\n"
        f"OHLC: {_fmt(row.get('open'))} / {_fmt(row.get('high'))} / "
        f"{_fmt(row.get('low'))} / {_fmt(row.get('close'))} "
        f"({_fmt(row.get('pct_change'))}%)\n"
        f"Tier: {row.get('tier') or 'N/A'} | Flags: {flags}\n"
        f"EMA5: {_fmt(row.get('ema5'))} | EMA10: {_fmt(row.get('ema10'))} | "
        f"SMA20: {_fmt(row.get('ma20'))} | Status: {row.get('ma_status')}\n"
        f"Jarak ke EMA5: {_fmt(row.get('dist_from_ema5_pct'))}% | "
        f"close_strength: {_fmt(row.get('close_strength'), 3)} "
        f"({_fmt(row.get('close_strength_pct'))}%)\n"
        f"SAR: {_fmt(row.get('sar_value'))} | SAR bullish: {row.get('sar_bullish')} | "
        f"SAR baru flip: {row.get('sar_just_flipped')}\n"
        f"RSI14: {_fmt(row.get('rsi14'))} | ATR14: {_fmt(row.get('atr14'))} "
        f"({_fmt(row.get('atr_pct'))}%)\n"
        f"Vol ratio 10: {_fmt(row.get('vol_ratio_10'))} | "
        f"Nilai transaksi: {_fmt(row.get('tx_value_bn'))} miliar IDR\n"
        f"High 5d: {_fmt(row.get('high_5d'))} | High 10d: {_fmt(row.get('high_10d'))} | "
        f"Low 5d: {_fmt(row.get('low_5d'))}\n"
        f"Upper shadow ratio: {_fmt(row.get('upper_shadow_ratio'), 3)}\n"
        f"Score: {_fmt(row.get('score'))}\n"
        f"Rekomendasi acuan: {label} — {reason}\n"
        f"Rencana acuan: entry close {_fmt(plan['entry_close'])} atau pullback EMA5 "
        f"{_fmt(plan['entry_pullback'])}; TP1 {_fmt(plan['tp1'])}; TP2 {_fmt(plan['tp2'])}; "
        f"SL {_fmt(plan['stop'])} (maks -{_fmt(plan['stop_pct'], 0)}%); "
        f"R:R {_fmt(plan['rr'])}; time-stop hari 3-5 jika sideways.\n"
        f"Berita 5 hari:\n{_news_block(_news_items(row))}"
    )


def build_prompt(
    candidates: list[dict[str, Any]],
    ihsg_news: list[dict[str, str]] | None = None,
) -> str:
    ihsg_block = _news_block(ihsg_news or [])
    if not candidates:
        return (
            "Tidak ada kandidat momentum 1-5 hari yang lolos filter hari ini.\n"
            "Tulis sentimen IHSG 1-2 kalimat dari berita berikut, lalu nyatakan "
            "tidak ada sinyal valid 1-5 hari hari ini.\n\n"
            f"Berita IHSG:\n{ihsg_block}"
        )
    blocks = "\n\n".join(candidate_block(row) for row in candidates)
    return (
        "Analisis IHSG dan kandidat momentum jangka pendek IDX berikut. "
        "Horizon 1-5 hari bursa, anti-FOMO. Gunakan angka dan berita yang "
        "diberikan. Jangan mengarang harga atau judul berita.\n"
        "Setiap kandidat harus memakai tepat satu rekomendasi: "
        "BUY ON CLOSE, BUY ON WEAKNESS, WAIT & SEE, atau HINDARI.\n"
        "Berita negatif kuat harus menurunkan rekomendasi ke WAIT & SEE atau HINDARI.\n\n"
        f"Berita IHSG:\n{ihsg_block}\n\n"
        f"{blocks}"
    )


_RETRY_STATUS_CODES = frozenset({403, 404, 429})


def _gemini_error_reason(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    status = getattr(exc, "status", None)
    message = getattr(exc, "message", None) or str(exc)
    prefix = code if code is not None else status
    if prefix is not None and str(prefix) and str(prefix) not in str(message):
        return f"{prefix}: {message}"
    return str(message)


def _is_gemini_api_error(exc: BaseException) -> bool:
    """True for 404/403/429 and google.genai ClientError/APIError."""
    try:
        from google.genai.errors import APIError, ClientError
    except Exception:  # noqa: BLE001
        APIError = ()  # type: ignore[assignment]
        ClientError = ()  # type: ignore[assignment]
    if isinstance(exc, (APIError, ClientError)):
        return True
    code = getattr(exc, "code", None)
    try:
        if int(code) in _RETRY_STATUS_CODES:
            return True
    except (TypeError, ValueError):
        pass
    blob = f"{getattr(exc, 'status', '')} {exc}"
    return any(str(status) in blob for status in _RETRY_STATUS_CODES)


EXIT_SYSTEM_INSTRUCTION = """
Anda adalah analis exit disiplin untuk posisi momentum 1-5 hari di BEI/IDX.
Jangan hype. Jangan mengarang harga. Pakai hanya data yang diberikan.
Keluarkan HTML Telegram saja: <b>, <i>, dan <code>. Jangan pakai Markdown.
Jangan pakai tag lain. Jangan tulis karakter <, >, atau & secara mentah.
Maksimal 8-10 baris.

Struktur wajib:
1. Header urgent sesuai trigger.
2. Harga beli, harga sekarang, PnL, hari holding, jarak ke EMA5 dan ke high.
3. Satu aksi jelas, tepat salah satu:
   JUAL SEMUA SEKARANG
   JUAL 50% & GESER SL KE HARGA BELI
   PERKETAT TRAILING STOP
4. Satu baris pengingat: data yfinance tertunda sekitar 15 menit; cek bid-offer live sebelum menjual.

Panduan aksi:
- HARD_STOP_LOSS, TRAILING_STOP_HIT, TP2_REACHED, TIME_STOP: JUAL SEMUA SEKARANG
- TP1_REACHED: JUAL 50% & GESER SL KE HARGA BELI
- INTRADAY_EXHAUSTION: PERKETAT TRAILING STOP
""".strip()

ACTION_SELL_ALL = "JUAL SEMUA SEKARANG"
ACTION_SELL_HALF = "JUAL 50% & GESER SL KE HARGA BELI"
ACTION_TIGHTEN = "PERKETAT TRAILING STOP"
YFINANCE_DELAY_REMINDER = (
    "Data yfinance tertunda sekitar 15 menit; cek bid-offer live sebelum menjual."
)


def exit_action_for(trigger_type: str) -> str:
    if trigger_type == "TP1_REACHED":
        return ACTION_SELL_HALF
    if trigger_type == "INTRADAY_EXHAUSTION":
        return ACTION_TIGHTEN
    return ACTION_SELL_ALL


def _call_gemini(
    client: Any,
    types: Any,
    prompt: str,
    model: str,
    system_instruction: str = SYSTEM_INSTRUCTION,
) -> str:
    logger.info("Memanggil Gemini %s", model)
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.3,
        ),
    )
    text = (getattr(response, "text", None) or "").strip()
    if not text:
        raise RuntimeError("Gemini mengembalikan respons kosong")
    return text


def _append_model_line(sanitized: str, model: str) -> str:
    footer = f"<i>Model: {html.escape(model, quote=False)}</i>"
    if sanitized:
        return f"{sanitized}\n\n{footer}"
    return footer


def _generate(prompt: str, system_instruction: str = SYSTEM_INSTRUCTION) -> str:
    if not gemini_configured():
        raise GeminiUnavailable("GEMINI_API_KEY tidak diset")

    from google import genai
    from google.genai import types

    client = genai.Client(api_key=GEMINI_API_KEY)
    primary = GEMINI_MODEL
    fallback = GEMINI_FALLBACK_MODEL
    used_model = primary
    try:
        text = _call_gemini(client, types, prompt, primary, system_instruction)
    except Exception as exc:
        if primary != fallback and _is_gemini_api_error(exc):
            logger.warning(
                "Gemini %s gagal (%s); mencoba fallback %s",
                primary,
                _gemini_error_reason(exc),
                fallback,
            )
            text = _call_gemini(client, types, prompt, fallback, system_instruction)
            used_model = fallback
        else:
            raise
    return _append_model_line(sanitize_telegram_html(text), used_model)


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


def build_exit_prompt(
    position: dict[str, Any],
    market_data: dict[str, Any],
    trigger_type: str,
) -> str:
    action = exit_action_for(trigger_type)
    return (
        "Buat alert jual singkat untuk posisi berikut. Jangan mengarang angka.\n"
        f"Trigger: {trigger_type}\n"
        f"Aksi wajib: {action}\n"
        f"Ticker: {position.get('ticker')}\n"
        f"Kategori: {position.get('category')}\n"
        f"Harga beli: {_fmt(position.get('buy_price'))}\n"
        f"Tanggal beli: {position.get('buy_date')}\n"
        f"SL: {_fmt(position.get('sl_price'))} | "
        f"TP1: {_fmt(position.get('tp1_price'))} | "
        f"TP2: {_fmt(position.get('tp2_price'))}\n"
        f"Harga sekarang: {_fmt(market_data.get('last_price'))}\n"
        f"Day open/high/low: {_fmt(market_data.get('day_open'))} / "
        f"{_fmt(market_data.get('day_high'))} / {_fmt(market_data.get('day_low'))}\n"
        f"PnL: {_fmt(market_data.get('pnl_pct'))}%\n"
        f"Holding days: {market_data.get('holding_days')}\n"
        f"Highest price: {_fmt(market_data.get('highest_price'))}\n"
        f"Drawdown from high: {_fmt(market_data.get('drawdown_from_high_pct'))}%\n"
        f"EMA5: {_fmt(market_data.get('ema5'))} | "
        f"Jarak ke EMA5: {_fmt(market_data.get('dist_ema5_pct'))}%\n"
        f"Jarak ke high: {_fmt(market_data.get('dist_high_pct'))}%\n"
        f"SAR: {_fmt(market_data.get('sar_value'))} | "
        f"RSI14: {_fmt(market_data.get('rsi14'))} | "
        f"vol_ratio_10: {_fmt(market_data.get('vol_ratio_10'))}\n"
        f"Upper shadow ratio: {_fmt(market_data.get('upper_shadow_ratio'), 3)}\n"
        f"Pengingat wajib: {YFINANCE_DELAY_REMINDER}"
    )


def fallback_exit_html(
    position: dict[str, Any],
    market_data: dict[str, Any],
    trigger_type: str,
    reason: str,
) -> str:
    ticker = html.escape(str(position.get("ticker") or ""))
    action = exit_action_for(trigger_type)
    lines = [
        f"<b>EXIT {html.escape(trigger_type)}</b> — <b>{ticker}</b>",
        (
            f"Beli <code>{_fmt(position.get('buy_price'))}</code> | "
            f"Now <code>{_fmt(market_data.get('last_price'))}</code> | "
            f"PnL <code>{_fmt(market_data.get('pnl_pct'))}%</code> | "
            f"Hold <code>{market_data.get('holding_days')}</code> hari"
        ),
        (
            f"EMA5 <code>{_fmt(market_data.get('ema5'))}</code> "
            f"(jarak <code>{_fmt(market_data.get('dist_ema5_pct'))}%</code>) | "
            f"High <code>{_fmt(market_data.get('highest_price'))}</code> "
            f"(jarak <code>{_fmt(market_data.get('dist_high_pct'))}%</code>)"
        ),
        f"<b>{html.escape(action)}</b>",
        f"<i>{html.escape(YFINANCE_DELAY_REMINDER)}</i>",
        f"<i>Analisis AI dilewati: {html.escape(reason)}</i>",
    ]
    return sanitize_telegram_html("\n".join(lines))


def analyze_exit_signal(
    position: dict[str, Any],
    market_data: dict[str, Any],
    trigger_type: str,
) -> str:
    if not gemini_configured():
        raise GeminiUnavailable("GEMINI_API_KEY tidak diset")
    prompt = build_exit_prompt(position, market_data, trigger_type)
    logger.info(
        "Memanggil Gemini %s untuk exit %s %s",
        GEMINI_MODEL,
        position.get("ticker"),
        trigger_type,
    )
    return _generate(prompt, system_instruction=EXIT_SYSTEM_INSTRUCTION)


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
        "<b>IDX Short-Term Momentum</b>",
        "<b>Analisis AI dilewati</b>",
        f"<i>{html.escape(reason)}</i>",
        "",
    ]
    lines.extend(_ihsg_fallback_lines(ihsg_news))
    lines.append("")

    if not candidates:
        lines.append("<b>Tidak ada sinyal valid 1-5 hari hari ini.</b>")
        lines.append("")
        lines.append(
            "<i>Cek Bid-Offer dan Broker Summary di Stockbit sebelum 15:50 WIB.</i>"
        )
        return sanitize_telegram_html("\n".join(lines))

    for index, row in enumerate(candidates, start=1):
        ticker = html.escape(str(row.get("ticker")))
        category = str(row.get("category") or CATEGORY_MIDCAP)
        rec, rec_reason = recommend_action(row)
        sentiment = news_sentiment_fallback(row)
        flags = _flags(row)
        plan = trading_plan(row)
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
            f"Teknikal: EMA5 <code>{_fmt(row.get('ema5'))}</code> "
            f"EMA10 <code>{_fmt(row.get('ema10'))}</code> "
            f"SMA20 <code>{_fmt(row.get('ma20'))}</code> "
            f"RSI <code>{_fmt(row.get('rsi14'))}</code> "
            f"SAR <code>{_fmt(row.get('sar_value'))}</code> "
            f"close_strength <code>{_fmt(row.get('close_strength'), 3)}</code> "
            f"vol_ratio_10 <code>{_fmt(row.get('vol_ratio_10'))}</code> "
            f"tx_value_bn <code>{_fmt(row.get('tx_value_bn'))}</code>"
        )
        lines.append(
            f"Rencana 1-5 hari: entry close 15:40-15:50 "
            f"<code>{_fmt(plan['entry_close'])}</code> atau pullback EMA5 "
            f"<code>{_fmt(plan['entry_pullback'])}</code>; "
            f"TP1 1-2 hari <code>{_fmt(plan['tp1'])}</code> "
            f"(+3 sampai +5% atau high_5d <code>{_fmt(row.get('high_5d'))}</code>); "
            f"TP2 3-5 hari <code>{_fmt(plan['tp2'])}</code> "
            f"(+6 sampai +10% atau high_10d <code>{_fmt(row.get('high_10d'))}</code>); "
            f"SL ketat <code>{_fmt(plan['stop'])}</code> "
            f"(low hari ini / EMA5 / maks -{_fmt(plan['stop_pct'], 0)}%, bukan SMA20); "
            f"R:R <code>{_fmt(plan['rr'])}</code>; "
            f"time-stop hari 3-5 jika sideways."
        )
        risk_notes: list[str] = []
        if FLAG_NEEDS_VOLUME in flags:
            risk_notes.append("volume tipis / belum konfirmasi")
        if FLAG_WEAK_CLOSE in flags:
            risk_notes.append("close lemah")
        if FLAG_OVEREXTENDED in flags:
            risk_notes.append("overextended dari EMA5")
        if FLAG_HIGH_UPPER_SHADOW in flags or (
            (_as_float(row.get("upper_shadow_ratio")) or 0) >= HIGH_UPPER_SHADOW_MIN
        ):
            risk_notes.append("upper shadow panjang")
        if FLAG_LOW_LIQUIDITY in flags or row.get("low_liquidity"):
            risk_notes.append("LOW_LIQUIDITY")
        if category == CATEGORY_MIDCAP:
            risk_notes.append("midcap: pakai ukuran posisi lebih kecil")
        if risk_notes:
            lines.append("Risiko: " + html.escape("; ".join(risk_notes)))
        lines.append("")

    lines.append(
        "<i>Cek Bid-Offer dan Broker Summary di Stockbit sebelum 15:50 WIB.</i>"
    )
    return sanitize_telegram_html("\n".join(lines))
