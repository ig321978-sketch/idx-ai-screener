#!/usr/bin/env python3
"""Telegram polling bot for on-demand IDX short-term momentum analysis."""

from __future__ import annotations

import logging
import sys

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from src.ai_analyst import GeminiUnavailable, analyze_candidates, fallback_html
from src.config import (
    CATEGORY_BLUECHIP,
    CATEGORY_MIDCAP,
    TELEGRAM_CHAT_ID,
    TELEGRAM_TOKEN,
    WATCHLIST_BLUECHIP_KEY,
    WATCHLIST_MIDCAP_KEY,
    add_watchlist_ticker,
    gemini_configured,
    load_watchlist_groups,
    normalize_ticker,
    parse_watchlist_category,
    remove_watchlist_ticker,
    setup_logging,
    ticker_category,
)
from src.data_fetcher import ticker_exists
from src.exit_monitor import run_exit_monitor
from src.news_fetcher import attach_news, fetch_ihsg_news
from src.portfolio_manager import (
    close_position,
    format_portfolio_html,
    open_buy,
    open_positions,
    update_stop,
)
from src.screener import analyze_ticker, screen_watchlist

logger = logging.getLogger("bot")


def _authorized(update: Update) -> bool:
    if not TELEGRAM_CHAT_ID:
        return False
    chat = update.effective_chat
    if chat is None:
        return False
    return str(chat.id) == str(TELEGRAM_CHAT_ID)


async def _guard(update: Update) -> bool:
    if _authorized(update):
        return True
    if update.message:
        await update.message.reply_text("Akses ditolak.")
    logger.warning("Perintah dari chat tidak diizinkan: %s", update.effective_chat)
    return False


def _analysis_for(
    rows: list[dict], ihsg_news: list[dict[str, str]] | None = None
) -> str:
    if not gemini_configured():
        return fallback_html(rows, "GEMINI_API_KEY tidak tersedia", ihsg_news=ihsg_news)
    try:
        return analyze_candidates(rows, ihsg_news=ihsg_news)
    except GeminiUnavailable as exc:
        return fallback_html(rows, str(exc), ihsg_news=ihsg_news)
    except Exception as exc:  # noqa: BLE001
        logger.error("Gemini gagal: %s", exc)
        return fallback_html(rows, f"Gemini gagal: {exc}", ihsg_news=ihsg_news)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    await cmd_help(update, context)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    text = (
        "<b>IDX Short-Term Momentum Bot</b>\n"
        "Strategi 1-5 hari bursa (BSJP): cari tren EMA5 di atas EMA20, "
        "RSI 50-70, volume minimal 1,5x rata-rata 20 hari, dan breakout atau "
        "pantulan dari EMA20. Anti-FOMO: jangan kejar harga yang sudah jauh "
        "dari EMA5. Entry di pre-close 15:40-15:50 WIB atau pullback ke EMA20. "
        "Stop 1-1,5 ATR, TP1 1,5x dan TP2 2,5x jarak stop, keluar di hari ke-5 "
        "jika belum bergerak.\n"
        "/analisa &lt;KODE&gt; — indikator + berita + analisis satu saham "
        "(tetap jalan meski tidak lolos filter; flag risiko dilampirkan)\n"
        "/scan — pindai watchlist momentum 1-5 hari\n"
        "/watchlist — tampilkan daftar pantau per kategori\n"
        "/add &lt;KODE&gt; [bluechip|midcap] — tambah kode (default midcap)\n"
        "/remove &lt;KODE&gt; — hapus kode\n"
        "/beli &lt;KODE&gt; &lt;HARGA_BELI&gt; [SL] [TP1] — catat posisi OPEN\n"
        "/jual &lt;KODE&gt; — tutup posisi OPEN\n"
        "/sl &lt;KODE&gt; &lt;HARGA_SL_BARU&gt; — ubah stop loss\n"
        "/posisi — daftar posisi OPEN\n"
        "/help — bantuan ini"
    )
    await update.message.reply_html(text)


async def cmd_analisa(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    if not context.args:
        await update.message.reply_text("Pakai: /analisa IMPC")
        return
    ticker = normalize_ticker(context.args[0])
    await update.message.reply_text(f"Menganalisis {ticker}...")
    try:
        snapshot = analyze_ticker(ticker)
    except Exception as exc:  # noqa: BLE001
        await update.message.reply_text(f"Gagal menganalisis {ticker}: {exc}")
        return
    ihsg_news = fetch_ihsg_news()
    snapshot = attach_news([snapshot])[0]
    text = _analysis_for([snapshot], ihsg_news=ihsg_news)
    await update.message.reply_html(text)


async def cmd_scan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    await update.message.reply_text("Memindai watchlist...")
    result = screen_watchlist()
    selected = attach_news(result["selected"])
    ihsg_news = fetch_ihsg_news()
    summary = (
        f"Dipindai {len(result['analyzed'])} ticker, "
        f"{len(result['candidates'])} lolos filter, "
        f"{len(selected)} dikirim ke analis."
    )
    await update.message.reply_text(summary)
    await update.message.reply_html(_analysis_for(selected, ihsg_news=ihsg_news))
    if result["failed"]:
        failed = ", ".join(item["ticker"] for item in result["failed"])
        await update.message.reply_text(f"Gagal diunduh: {failed}")


async def cmd_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    groups = load_watchlist_groups()
    blue = groups[WATCHLIST_BLUECHIP_KEY]
    mid = groups[WATCHLIST_MIDCAP_KEY]
    total = len(blue) + len(mid)
    text = (
        f"<b>Watchlist</b> ({total})\n"
        f"<b>liquid_bluechip</b> ({len(blue)})\n"
        f"<code>{', '.join(blue) if blue else '(kosong)'}</code>\n"
        f"<b>midcap_aggressive</b> ({len(mid)})\n"
        f"<code>{', '.join(mid) if mid else '(kosong)'}</code>"
    )
    await update.message.reply_html(text)


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    if not context.args:
        await update.message.reply_text("Pakai: /add BBCA bluechip")
        return
    ticker = normalize_ticker(context.args[0])
    category = parse_watchlist_category(
        context.args[1] if len(context.args) > 1 else "midcap"
    )
    await update.message.reply_text(f"Memvalidasi {ticker}...")
    if not ticker_exists(ticker):
        await update.message.reply_text(f"{ticker} tidak ditemukan di yfinance.")
        return
    groups = load_watchlist_groups()
    existing = groups[WATCHLIST_BLUECHIP_KEY] + groups[WATCHLIST_MIDCAP_KEY]
    if ticker in existing and ticker_category(ticker) == category:
        await update.message.reply_text(f"{ticker} sudah ada di watchlist.")
        return
    groups = add_watchlist_ticker(ticker, category=category)
    label = "bluechip" if category == CATEGORY_BLUECHIP else "midcap"
    total = len(groups[WATCHLIST_BLUECHIP_KEY]) + len(groups[WATCHLIST_MIDCAP_KEY])
    await update.message.reply_text(
        f"{ticker} ditambahkan sebagai {label}. Total {total}."
    )


async def cmd_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    if not context.args:
        await update.message.reply_text("Pakai: /remove BBCA")
        return
    ticker = normalize_ticker(context.args[0])
    groups = load_watchlist_groups()
    existing = groups[WATCHLIST_BLUECHIP_KEY] + groups[WATCHLIST_MIDCAP_KEY]
    if ticker not in existing:
        await update.message.reply_text(f"{ticker} tidak ada di watchlist.")
        return
    groups = remove_watchlist_ticker(ticker)
    total = len(groups[WATCHLIST_BLUECHIP_KEY]) + len(groups[WATCHLIST_MIDCAP_KEY])
    await update.message.reply_text(f"{ticker} dihapus. Total {total}.")


def _parse_price(raw: str) -> float:
    text = (raw or "").strip().replace(",", "")
    value = float(text)
    if value <= 0:
        raise ValueError("harga harus lebih dari 0")
    return value


async def cmd_beli(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Pakai: /beli BBCA 9000 [SL] [TP1]")
        return
    ticker = normalize_ticker(context.args[0])
    try:
        buy_price = _parse_price(context.args[1])
        sl_price = _parse_price(context.args[2]) if len(context.args) > 2 else None
        tp1_price = _parse_price(context.args[3]) if len(context.args) > 3 else None
    except ValueError:
        await update.message.reply_text("Harga tidak valid. Pakai: /beli BBCA 9000 [SL] [TP1]")
        return
    await update.message.reply_text(f"Mencatat {ticker}...")
    try:
        position = open_buy(ticker, buy_price, sl_price=sl_price, tp1_price=tp1_price)
    except Exception as exc:  # noqa: BLE001
        await update.message.reply_text(f"Gagal mencatat {ticker}: {exc}")
        return
    await update.message.reply_html(
        "<b>Posisi OPEN</b>\n"
        f"<b>{position['ticker']}</b> <code>{position['category']}</code>\n"
        f"Beli <code>{position['buy_price']:.2f}</code> tgl <code>{position['buy_date']}</code>\n"
        f"SL <code>{position['sl_price']:.2f}</code> "
        f"TP1 <code>{position['tp1_price']:.2f}</code> "
        f"TP2 <code>{position['tp2_price']:.2f}</code>"
    )


async def cmd_jual(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    if not context.args:
        await update.message.reply_text("Pakai: /jual BBCA")
        return
    ticker = normalize_ticker(context.args[0])
    try:
        position = close_position(ticker)
    except Exception as exc:  # noqa: BLE001
        await update.message.reply_text(str(exc))
        return
    await update.message.reply_text(f"{position['ticker']} ditutup (CLOSED).")


async def cmd_sl(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Pakai: /sl BBCA 8800")
        return
    ticker = normalize_ticker(context.args[0])
    try:
        sl_price = _parse_price(context.args[1])
        position = update_stop(ticker, sl_price)
    except Exception as exc:  # noqa: BLE001
        await update.message.reply_text(f"Gagal ubah SL: {exc}")
        return
    await update.message.reply_html(
        f"SL <b>{position['ticker']}</b> sekarang <code>{position['sl_price']:.2f}</code>"
    )


async def cmd_posisi(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    rows = open_positions()
    await update.message.reply_html(format_portfolio_html(rows))


async def job_monitor_exit(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        run_exit_monitor(force=False, dry_run=False)
    except Exception as exc:  # noqa: BLE001
        logger.error("Job monitor exit gagal: %s", exc)


def main() -> int:
    setup_logging()
    if not TELEGRAM_TOKEN:
        logger.error("TELEGRAM_TOKEN wajib diisi untuk menjalankan bot")
        return 1
    if not TELEGRAM_CHAT_ID:
        logger.error("TELEGRAM_CHAT_ID wajib diisi agar bot terbatas ke satu chat")
        return 1

    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("analisa", cmd_analisa))
    app.add_handler(CommandHandler("scan", cmd_scan))
    app.add_handler(CommandHandler("watchlist", cmd_watchlist))
    app.add_handler(CommandHandler("add", cmd_add))
    app.add_handler(CommandHandler("remove", cmd_remove))
    app.add_handler(CommandHandler("beli", cmd_beli))
    app.add_handler(CommandHandler("jual", cmd_jual))
    app.add_handler(CommandHandler("sl", cmd_sl))
    app.add_handler(CommandHandler("posisi", cmd_posisi))
    if app.job_queue is None:
        logger.error(
            'Job queue tidak tersedia. Pasang python-telegram-bot[job-queue].'
        )
        return 1
    app.job_queue.run_repeating(job_monitor_exit, interval=300, first=15)
    logger.info("Bot polling dimulai; monitor exit setiap 300 detik")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


if __name__ == "__main__":
    sys.exit(main())
