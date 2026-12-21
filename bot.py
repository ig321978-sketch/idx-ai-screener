#!/usr/bin/env python3
"""Telegram polling bot for on-demand IDX analysis."""

from __future__ import annotations

import logging
import sys

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from src.ai_analyst import GeminiUnavailable, analyze_candidates, fallback_html
from src.config import (
    TELEGRAM_CHAT_ID,
    TELEGRAM_TOKEN,
    gemini_configured,
    load_watchlist,
    normalize_ticker,
    save_watchlist,
    setup_logging,
)
from src.data_fetcher import ticker_exists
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


def _analysis_for(rows: list[dict]) -> str:
    if not rows:
        return "<i>Tidak ada data untuk dianalisis.</i>"
    if not gemini_configured():
        return fallback_html(rows, "GEMINI_API_KEY tidak tersedia")
    try:
        return analyze_candidates(rows)
    except GeminiUnavailable as exc:
        return fallback_html(rows, str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.error("Gemini gagal: %s", exc)
        return fallback_html(rows, f"Gemini gagal: {exc}")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    await cmd_help(update, context)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    text = (
        "<b>IDX AI Screener Bot</b>\n"
        "/analisa &lt;KODE&gt; — indikator + analisis satu saham\n"
        "/scan — pindai watchlist\n"
        "/watchlist — tampilkan daftar pantau\n"
        "/add &lt;KODE&gt; — tambah kode (divalidasi ke yfinance)\n"
        "/remove &lt;KODE&gt; — hapus kode\n"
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
    text = _analysis_for([snapshot])
    await update.message.reply_html(text)


async def cmd_scan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    await update.message.reply_text("Memindai watchlist...")
    result = screen_watchlist()
    selected = result["selected"]
    summary = (
        f"Dipindai {len(result['analyzed'])} ticker, "
        f"{len(result['candidates'])} lolos filter, "
        f"{len(selected)} dikirim ke analis."
    )
    await update.message.reply_text(summary)
    if selected:
        await update.message.reply_html(_analysis_for(selected))
    if result["failed"]:
        failed = ", ".join(item["ticker"] for item in result["failed"])
        await update.message.reply_text(f"Gagal diunduh: {failed}")


async def cmd_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    tickers = load_watchlist()
    body = ", ".join(tickers) if tickers else "(kosong)"
    await update.message.reply_html(f"<b>Watchlist</b> ({len(tickers)})\n<code>{body}</code>")


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    if not context.args:
        await update.message.reply_text("Pakai: /add BBCA")
        return
    ticker = normalize_ticker(context.args[0])
    await update.message.reply_text(f"Memvalidasi {ticker}...")
    if not ticker_exists(ticker):
        await update.message.reply_text(f"{ticker} tidak ditemukan di yfinance.")
        return
    tickers = load_watchlist()
    if ticker in tickers:
        await update.message.reply_text(f"{ticker} sudah ada di watchlist.")
        return
    tickers.append(ticker)
    save_watchlist(tickers)
    await update.message.reply_text(f"{ticker} ditambahkan. Total {len(tickers)}.")


async def cmd_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _guard(update):
        return
    if not context.args:
        await update.message.reply_text("Pakai: /remove BBCA")
        return
    ticker = normalize_ticker(context.args[0])
    tickers = load_watchlist()
    if ticker not in tickers:
        await update.message.reply_text(f"{ticker} tidak ada di watchlist.")
        return
    tickers = [item for item in tickers if item != ticker]
    save_watchlist(tickers)
    await update.message.reply_text(f"{ticker} dihapus. Total {len(tickers)}.")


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
    logger.info("Bot polling dimulai")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
    return 0


if __name__ == "__main__":
    sys.exit(main())
