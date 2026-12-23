#!/usr/bin/env python3
"""CLI for the IDX short-term momentum screener."""

from __future__ import annotations

import argparse
import logging
import sys
from typing import Any

from src.ai_analyst import GeminiUnavailable, analyze_candidates, fallback_html
from src.config import gemini_configured, load_watchlist, normalize_ticker, setup_logging
from src.db_logger import log_signals
from src.exit_monitor import run_exit_monitor
from src.news_fetcher import attach_news, fetch_ihsg_news, format_news_lines
from src.portfolio_manager import format_portfolio_html, format_portfolio_summary, load_positions
from src.report_schedule import (
    latest_data_date,
    no_data_today_html,
    now_wib,
    report_header_html,
)
from src.screener import analyze_ticker, screen_watchlist
from src.telegram_notifier import send_html

logger = logging.getLogger("main")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Screener momentum 1-5 hari IDX + berita + analis Gemini + notifikasi Telegram"
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Cetak hasil ke terminal; jangan kirim Telegram atau tulis database",
    )
    parser.add_argument(
        "--ticker",
        type=str,
        help="Analisis satu kode saham dan lewati filter screener",
    )
    parser.add_argument(
        "--monitor-exit",
        action="store_true",
        help="Pantau posisi OPEN dan kirim alert jual jika trigger terpenuhi",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Jalankan monitor exit meski di luar jam bursa IDX",
    )
    parser.add_argument(
        "--scheduled",
        action="store_true",
        help="Mode laporan sore terjadwal: hanya kirim rekomendasi dari data hari ini",
    )
    return parser.parse_args(argv)


def format_indicator_table(row: dict[str, Any]) -> str:
    flags = ", ".join(row.get("flags") or []) or "-"
    risk_flags = ", ".join(row.get("risk_flags") or []) or "-"
    lines = [
        f"=== {row['ticker']} ===",
        f"category          : {row.get('category')}",
        f"date              : {row['date']}",
        f"open              : {row['open']:.4f}",
        f"high              : {row['high']:.4f}",
        f"low               : {row['low']:.4f}",
        f"close             : {row['close']:.4f}",
        f"pct_change        : {row['pct_change']:.4f}",
        f"ema5              : {row['ema5']:.4f}",
        f"ema10             : {row['ema10']:.4f}",
        f"ema5_prev         : {row['ema5_prev']:.4f}",
        f"ema10_prev        : {row['ema10_prev']:.4f}",
        f"ema20             : {row['ema20']:.4f}",
        f"ma20              : {row['ma20']:.4f}",
        f"ma_status         : {row['ma_status']}",
        f"dist_from_ema5_pct: {row['dist_from_ema5_pct']:.4f}",
        f"close_strength    : {row['close_strength']:.4f}",
        f"close_strength_pct: {row['close_strength_pct']:.4f}",
        f"upper_shadow_ratio: {row['upper_shadow_ratio']:.4f}",
        f"sar_value         : {row['sar_value']:.4f}",
        f"sar_bullish       : {row['sar_bullish']}",
        f"sar_just_flipped  : {row['sar_just_flipped']}",
        f"rsi14             : {row['rsi14']:.4f}",
        f"rsi_prev          : {row['rsi_prev']:.4f}",
        f"atr14             : {row['atr14']:.4f}",
        f"atr_pct           : {row['atr_pct']:.4f}",
        f"volume            : {row['volume']:.0f}",
        f"vol_ma10          : {row['vol_ma10']:.2f}",
        f"vol_ratio_10      : {row['vol_ratio_10']:.4f}",
        f"vol_ma20          : {row['vol_ma20']:.2f}",
        f"vol_ratio_20      : {row['vol_ratio_20']:.4f}",
        f"tx_value_idr      : {row.get('tx_value_idr', 0):.2f}",
        f"tx_value_bn       : {row.get('tx_value_bn', 0):.2f}",
        f"high_5d           : {row['high_5d']:.4f}",
        f"high_10d          : {row['high_10d']:.4f}",
        f"low_5d            : {row['low_5d']:.4f}",
        f"prior_high_10d    : {row['prior_high_10d']:.4f}",
        f"breakout_10d      : {row['breakout_10d']}",
        f"ema20_bounce      : {row['ema20_bounce']}",
        f"tier              : {row.get('tier')}",
        f"flags             : {flags}",
        f"risk_flags        : {risk_flags}",
        f"score             : {row.get('score', 0):.4f}",
    ]
    news = row.get("news")
    if news is not None:
        lines.append("news              :")
        lines.extend(f"  {item}" for item in format_news_lines(news))
    return "\n".join(lines)


def print_ihsg_news(ihsg_news: list[dict[str, str]]) -> None:
    print("=== IHSG news ===")
    for line in format_news_lines(ihsg_news):
        print(line)


def run_ai(
    candidates: list[dict[str, Any]],
    dry_run: bool,
    ihsg_news: list[dict[str, str]] | None = None,
) -> tuple[str, bool]:
    """Return (html_or_text, gemini_ran). Gemini failure uses deterministic fallback."""
    if not gemini_configured():
        reason = "GEMINI_API_KEY tidak tersedia; analisis AI dilewati."
        print(reason)
        logger.warning(reason)
        return fallback_html(candidates, reason, ihsg_news=ihsg_news), False

    try:
        text = analyze_candidates(candidates, ihsg_news=ihsg_news)
        print("\n--- Analisis Gemini ---")
        print(text)
        print("Gemini: berjalan")
        return text, True
    except GeminiUnavailable as exc:
        reason = str(exc)
        print(f"Analisis AI dilewati: {reason}")
        logger.warning(reason)
        return fallback_html(candidates, reason, ihsg_news=ihsg_news), False
    except Exception as exc:  # noqa: BLE001
        reason = f"Gemini gagal: {exc}"
        logger.error(reason)
        print(reason)
        return fallback_html(candidates, reason, ihsg_news=ihsg_news), False


def handle_single(ticker: str, dry_run: bool) -> int:
    code = normalize_ticker(ticker)
    try:
        snapshot = analyze_ticker(code)
    except Exception as exc:  # noqa: BLE001
        logger.error("Gagal mengambil/menghitung %s: %s", code, exc)
        print(f"Gagal menganalisis {code}: {exc}")
        return 1

    ihsg_news = fetch_ihsg_news()
    snapshot = attach_news([snapshot])[0]
    print_ihsg_news(ihsg_news)
    print()
    print(format_indicator_table(snapshot))
    analysis, gemini_ran = run_ai([snapshot], dry_run=dry_run, ihsg_news=ihsg_news)
    if not gemini_ran:
        print("Gemini: dilewati")
        print(analysis)

    if not dry_run:
        payload = analysis if analysis.startswith("<") else f"<pre>{analysis}</pre>"
        if not send_html(payload):
            logger.error("Pengiriman Telegram gagal")
            log_signals([snapshot], ai_summary=analysis)
            return 1
        log_signals([snapshot], ai_summary=analysis)
    return 0


def handle_monitor(force: bool, dry_run: bool) -> int:
    summary = run_exit_monitor(force=force, dry_run=dry_run)
    if summary.get("send_failed"):
        return 1
    if summary.get("failed") and not summary.get("results"):
        return 1
    return 0


def handle_scan(dry_run: bool, scheduled: bool = False) -> int:
    positions = load_positions()
    print(format_portfolio_summary(positions))
    print()

    watchlist = load_watchlist()
    logger.info("Memindai %s ticker", len(watchlist))
    result = screen_watchlist(watchlist)

    print(
        f"Dipindai: {len(result['analyzed'])} | Gagal: {len(result['failed'])} | "
        f"Likuiditas rendah: {len(result.get('excluded_liquidity') or [])}"
    )
    if result["failed"]:
        print("Ticker gagal:")
        for item in result["failed"]:
            print(f"  - {item['ticker']}: {item['error']}")
    if result.get("excluded_liquidity"):
        skipped = ", ".join(row["ticker"] for row in result["excluded_liquidity"])
        print(f"Dilewati karena likuiditas: {skipped}")

    print(f"Kandidat lolos filter: {len(result['candidates'])}")
    data_date = latest_data_date(result["analyzed"])
    print(f"Tanggal data harga: {data_date}")
    if scheduled and not result["analyzed"]:
        # Jangan kirim laporan kosong; run cadangan berikutnya akan mencoba lagi.
        logger.error("Semua data saham gagal diunduh; laporan tidak dikirim")
        return 1
    if scheduled:
        today = now_wib().strftime("%Y-%m-%d")
        if data_date != today:
            logger.warning("Data terakhir %s, bukan hari ini (%s)", data_date, today)
            notice = no_data_today_html(data_date, now_wib())
            print(notice)
            if not dry_run and not send_html(notice):
                logger.error("Pengiriman Telegram gagal")
                return 1
            return 0
        # Satu saham bisa tertinggal (suspensi atau data Yahoo kosong).
        fresh = [row for row in result["selected"] if str(row["date"]) == today]
        if len(fresh) < len(result["selected"]):
            logger.warning(
                "%s kandidat dilewati karena datanya bukan hari ini",
                len(result["selected"]) - len(fresh),
            )
        result["selected"] = fresh

    ihsg_news = fetch_ihsg_news()
    print_ihsg_news(ihsg_news)
    selected = attach_news(result["selected"])
    for row in selected:
        print()
        print(format_indicator_table(row))

    analysis, gemini_ran = run_ai(selected, dry_run=dry_run, ihsg_news=ihsg_news)
    if not gemini_ran:
        print("Gemini: dilewati")
        print(analysis)

    send_failed = False
    if not dry_run:
        payload = analysis if str(analysis).startswith("<") else f"<pre>{analysis}</pre>"
        header = report_header_html(data_date, now_wib(), scheduled)
        payload = f"{header}\n\n{format_portfolio_html(positions)}\n\n{payload}"
        if not send_html(payload):
            logger.error("Pengiriman Telegram gagal")
            send_failed = True
        log_signals(selected, ai_summary=analysis)

    if send_failed:
        return 1
    if not result["analyzed"] and result["failed"]:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    args = parse_args(argv)
    try:
        if args.monitor_exit:
            return handle_monitor(force=args.force, dry_run=args.dry_run)
        if args.ticker:
            return handle_single(args.ticker, dry_run=args.dry_run)
        return handle_scan(dry_run=args.dry_run, scheduled=args.scheduled)
    except KeyboardInterrupt:
        logger.info("Dihentikan pengguna")
        return 130


if __name__ == "__main__":
    sys.exit(main())
