"""Intraday exit monitor for OPEN portfolio positions."""

from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from typing import Any

import numpy as np
import pandas as pd

from src.ai_analyst import GeminiUnavailable, analyze_exit_signal, fallback_exit_html
from src.config import gemini_configured, normalize_ticker
from src.data_fetcher import fetch_ohlcv, pause_between_requests
from src.indicators import compute_indicators, upper_shadow_ratio
from src.portfolio_manager import (
    WIB,
    iso_wib,
    load_positions,
    now_wib,
    open_positions,
    replace_position,
    today_wib,
)
from src.swing_rules import MAX_HOLD_DAYS
from src.telegram_notifier import send_html

logger = logging.getLogger(__name__)

TRIGGER_HARD_STOP = "HARD_STOP_LOSS"
TRIGGER_TRAILING = "TRAILING_STOP_HIT"
TRIGGER_TP2 = "TP2_REACHED"
TRIGGER_TP1 = "TP1_REACHED"
TRIGGER_EXHAUSTION = "INTRADAY_EXHAUSTION"
TRIGGER_TIME_STOP = "TIME_STOP"

COOLDOWN_TRIGGERS = frozenset({TRIGGER_HARD_STOP, TRIGGER_TRAILING})
COOLDOWN_MINUTES = 60
TRAILING_ARM_PCT = 1.04
TRAILING_DRAWDOWN_PCT = -2.5
EXHAUSTION_GAIN = 0.05
EXHAUSTION_SHADOW = 0.50
EXHAUSTION_RSI = 78.0
TIME_STOP_MIN_DAYS = MAX_HOLD_DAYS
TIME_STOP_PNL_MAX = 2.0
TIME_STOP_AFTER = time(14, 30)

INTRADAY_PERIOD = "5d"
INTRADAY_INTERVAL = "5m"
DAILY_PERIOD = "3mo"
DAILY_INTERVAL = "1d"


def is_weekend(moment: datetime | None = None) -> bool:
    stamp = moment or now_wib()
    return stamp.weekday() >= 5


def in_idx_session(moment: datetime | None = None) -> bool:
    """IDX cash session windows in Asia/Jakarta, inclusive."""
    stamp = moment or now_wib()
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=WIB)
    else:
        stamp = stamp.astimezone(WIB)
    if stamp.weekday() >= 5:
        return False
    clock = stamp.time()
    if stamp.weekday() <= 3:  # Mon-Thu
        morning = time(9, 5) <= clock <= time(12, 0)
        afternoon = time(13, 30) <= clock <= time(15, 50)
        return morning or afternoon
    # Friday
    morning = time(9, 5) <= clock <= time(11, 30)
    afternoon = time(14, 0) <= clock <= time(15, 50)
    return morning or afternoon


def holding_days(buy_date: str, today: str | None = None) -> int:
    end = today or today_wib()
    try:
        start = np.datetime64(str(buy_date)[:10])
        finish = np.datetime64(str(end)[:10])
    except (TypeError, ValueError):
        return 0
    if finish < start:
        return 0
    return int(np.busday_count(start, finish))


def _session_slice(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return frame
    last_day = frame.index[-1]
    if hasattr(last_day, "strftime"):
        day_key = last_day.strftime("%Y-%m-%d")
    else:
        day_key = str(last_day)[:10]
    mask = []
    for idx in frame.index:
        key = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
        mask.append(key == day_key)
    return frame.loc[mask]


def fetch_intraday_snapshot(ticker: str) -> dict[str, float]:
    frame = fetch_ohlcv(ticker, period=INTRADAY_PERIOD, interval=INTRADAY_INTERVAL)
    session = _session_slice(frame)
    if session is None or session.empty:
        raise RuntimeError(f"{ticker}: data intraday 5m kosong")
    last_price = float(session["Close"].iloc[-1])
    day_high = float(session["High"].max())
    day_low = float(session["Low"].min())
    day_open = float(session["Open"].iloc[0])
    return {
        "last_price": last_price,
        "day_high": day_high,
        "day_low": day_low,
        "day_open": day_open,
    }


def fetch_daily_indicators(ticker: str, category: str) -> dict[str, Any]:
    frame = fetch_ohlcv(ticker, period=DAILY_PERIOD, interval=DAILY_INTERVAL)
    snapshot = compute_indicators(frame, ticker, category=category)
    return snapshot


def build_market_data(position: dict[str, Any]) -> dict[str, Any]:
    ticker = normalize_ticker(position["ticker"])
    category = str(position.get("category") or "MIDCAP_AGGRESSIVE")
    intra = fetch_intraday_snapshot(ticker)
    pause_between_requests()
    daily = fetch_daily_indicators(ticker, category)
    last_price = float(intra["last_price"])
    day_high = float(intra["day_high"])
    day_low = float(intra["day_low"])
    day_open = float(intra["day_open"])
    buy_price = float(position["buy_price"])
    highest = float(position.get("highest_price") or buy_price)
    if day_high > highest:
        highest = day_high
    if last_price > highest:
        highest = last_price
    pnl_pct = ((last_price - buy_price) / buy_price * 100.0) if buy_price else 0.0
    drawdown = ((last_price - highest) / highest * 100.0) if highest else 0.0
    days = holding_days(str(position.get("buy_date") or today_wib()))
    shadow = upper_shadow_ratio(day_open, day_high, day_low, last_price)
    ema5 = float(daily["ema5"])
    dist_ema5_pct = ((last_price - ema5) / ema5 * 100.0) if ema5 else 0.0
    dist_high_pct = drawdown
    return {
        "ticker": ticker,
        "category": category,
        "last_price": last_price,
        "day_high": day_high,
        "day_low": day_low,
        "day_open": day_open,
        "ema5": ema5,
        "sar_value": float(daily["sar_value"]),
        "rsi14": float(daily["rsi14"]),
        "vol_ratio_20": float(daily["vol_ratio_20"]),
        "upper_shadow_ratio": shadow,
        "highest_price": highest,
        "pnl_pct": pnl_pct,
        "drawdown_from_high_pct": drawdown,
        "holding_days": days,
        "dist_ema5_pct": dist_ema5_pct,
        "dist_high_pct": dist_high_pct,
        "daily_date": daily.get("date"),
    }


def evaluate_trigger(
    position: dict[str, Any],
    market: dict[str, Any],
    moment: datetime | None = None,
) -> str | None:
    stamp = moment or now_wib()
    last_price = float(market["last_price"])
    buy_price = float(position["buy_price"])
    sl_price = float(position["sl_price"])
    tp1_price = float(position["tp1_price"])
    tp2_price = float(position["tp2_price"])
    highest = float(market["highest_price"])
    drawdown = float(market["drawdown_from_high_pct"])
    ema5 = float(market["ema5"])
    day_high = float(market["day_high"])
    shadow = float(market["upper_shadow_ratio"])
    rsi14 = float(market["rsi14"])
    pnl_pct = float(market["pnl_pct"])
    days = int(market["holding_days"])

    if last_price <= sl_price:
        return TRIGGER_HARD_STOP
    if highest >= buy_price * TRAILING_ARM_PCT and (
        drawdown <= TRAILING_DRAWDOWN_PCT or last_price < ema5
    ):
        return TRIGGER_TRAILING
    if last_price >= tp2_price and not position.get("tp2_notified"):
        return TRIGGER_TP2
    if last_price >= tp1_price and not position.get("tp1_notified"):
        return TRIGGER_TP1
    gain_from_buy = ((day_high - buy_price) / buy_price) if buy_price else 0.0
    if gain_from_buy >= EXHAUSTION_GAIN and (shadow >= EXHAUSTION_SHADOW or rsi14 >= EXHAUSTION_RSI):
        return TRIGGER_EXHAUSTION
    if (
        days >= TIME_STOP_MIN_DAYS
        and pnl_pct <= TIME_STOP_PNL_MAX
        and stamp.astimezone(WIB).time() >= TIME_STOP_AFTER
        and not _time_stop_sent_today(position, stamp)
    ):
        return TRIGGER_TIME_STOP
    return None


def _parse_alert_at(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=WIB)
    return stamp.astimezone(WIB)


def _time_stop_sent_today(position: dict[str, Any], moment: datetime) -> bool:
    if position.get("last_alert_type") != TRIGGER_TIME_STOP:
        return False
    last_at = _parse_alert_at(position.get("last_alert_at"))
    if last_at is None:
        return False
    return last_at.date() == moment.astimezone(WIB).date()


def should_emit_alert(
    position: dict[str, Any],
    trigger: str,
    moment: datetime | None = None,
) -> bool:
    stamp = moment or now_wib()
    last_type = position.get("last_alert_type")
    if trigger == TRIGGER_TIME_STOP:
        if stamp.astimezone(WIB).time() < TIME_STOP_AFTER:
            return False
        return not _time_stop_sent_today(position, stamp)
    if last_type != trigger:
        return True
    if trigger in COOLDOWN_TRIGGERS:
        last_at = _parse_alert_at(position.get("last_alert_at"))
        if last_at is None:
            return True
        return stamp.astimezone(WIB) - last_at >= timedelta(minutes=COOLDOWN_MINUTES)
    return False


def _exit_html(position: dict[str, Any], market: dict[str, Any], trigger: str) -> tuple[str, bool]:
    if not gemini_configured():
        reason = "GEMINI_API_KEY tidak tersedia; analisis AI dilewati."
        logger.warning(reason)
        return fallback_exit_html(position, market, trigger, reason), False
    try:
        html = analyze_exit_signal(position, market, trigger)
        return html, True
    except GeminiUnavailable as exc:
        logger.warning("%s", exc)
        return fallback_exit_html(position, market, trigger, str(exc)), False
    except Exception as exc:  # noqa: BLE001
        logger.error("Gemini exit gagal: %s", exc)
        return fallback_exit_html(position, market, trigger, f"Gemini gagal: {exc}"), False


def _apply_alert_state(position: dict[str, Any], trigger: str, moment: datetime) -> None:
    position["last_alert_type"] = trigger
    position["last_alert_at"] = iso_wib(moment)
    if trigger == TRIGGER_TP1:
        position["tp1_notified"] = True
    if trigger == TRIGGER_TP2:
        position["tp1_notified"] = True
        position["tp2_notified"] = True


def monitor_position(
    position: dict[str, Any],
    dry_run: bool = False,
    moment: datetime | None = None,
) -> dict[str, Any]:
    stamp = moment or now_wib()
    ticker = position["ticker"]
    market = build_market_data(position)
    old_high = float(position.get("highest_price") or position["buy_price"])
    new_high = float(market["highest_price"])
    if new_high > old_high:
        position["highest_price"] = new_high

    trigger = evaluate_trigger(position, market, stamp)
    result = {
        "ticker": ticker,
        "market": market,
        "trigger": trigger,
        "alerted": False,
        "gemini_ran": False,
        "html": None,
        "skipped_cooldown": False,
    }

    if not trigger:
        logger.info(
            "%s last=%.2f pnl=%.2f%% high=%.2f dd=%.2f%% hold=%sd — tidak ada trigger",
            ticker,
            market["last_price"],
            market["pnl_pct"],
            market["highest_price"],
            market["drawdown_from_high_pct"],
            market["holding_days"],
        )
        if not dry_run and new_high > old_high:
            replace_position(position)
        elif dry_run and new_high > old_high:
            logger.info("%s dry-run: highest_price %.2f -> %.2f (tidak disimpan)", ticker, old_high, new_high)
        return result

    if not should_emit_alert(position, trigger, stamp):
        result["skipped_cooldown"] = True
        logger.info("%s trigger %s ditahan (cooldown / sudah dikirim)", ticker, trigger)
        if not dry_run and new_high > old_high:
            replace_position(position)
        return result

    html, gemini_ran = _exit_html(position, market, trigger)
    result["html"] = html
    result["gemini_ran"] = gemini_ran
    result["alerted"] = True

    if dry_run:
        logger.info("%s dry-run trigger %s; Telegram tidak dikirim", ticker, trigger)
        return result

    sent = send_html(html)
    if not sent:
        logger.error("Gagal kirim alert exit %s", ticker)
        result["send_failed"] = True
        if new_high > old_high:
            replace_position(position)
        return result

    _apply_alert_state(position, trigger, stamp)
    replace_position(position)
    return result


def run_exit_monitor(force: bool = False, dry_run: bool = False) -> dict[str, Any]:
    stamp = now_wib()
    summary: dict[str, Any] = {
        "skipped": False,
        "reason": None,
        "results": [],
        "failed": [],
        "send_failed": False,
        "open_count": 0,
    }
    if not force and not in_idx_session(stamp):
        reason = (
            f"Di luar jam bursa IDX ({stamp.strftime('%Y-%m-%d %H:%M')} WIB); "
            "monitor dilewati. Pakai --force untuk memaksa."
        )
        logger.info(reason)
        print(reason)
        summary["skipped"] = True
        summary["reason"] = reason
        return summary

    positions = load_positions()
    opens = open_positions(positions)
    summary["open_count"] = len(opens)
    print(f"Monitor exit: {len(opens)} posisi OPEN @ {stamp.strftime('%Y-%m-%d %H:%M')} WIB")
    if not opens:
        print("Tidak ada posisi OPEN.")
        return summary

    working = list(positions)
    for index, position in enumerate(opens):
        ticker = position["ticker"]
        try:
            result = monitor_position(position, dry_run=dry_run, moment=stamp)
            market = result["market"]
            print(
                f"{ticker}: last={market['last_price']:.2f} buy={position['buy_price']:.2f} "
                f"pnl={market['pnl_pct']:.2f}% high={market['highest_price']:.2f} "
                f"dd={market['drawdown_from_high_pct']:.2f}% hold={market['holding_days']}d "
                f"ema5={market['ema5']:.2f} rsi14={market['rsi14']:.2f} "
                f"trigger={result['trigger'] or '-'}"
            )
            if result.get("skipped_cooldown"):
                print(f"  alert ditahan untuk {result['trigger']}")
            if result.get("html"):
                print("--- Alert HTML ---")
                print(result["html"])
                if result.get("gemini_ran"):
                    print("Gemini: berjalan")
                else:
                    print("Gemini: dilewati")
            if result.get("send_failed"):
                summary["send_failed"] = True
            summary["results"].append(result)
            # keep in-memory highest_price in working copy for dry-run reporting
            for item in working:
                if item.get("ticker") == ticker and item.get("status") == "OPEN":
                    item["highest_price"] = position.get("highest_price")
        except Exception as exc:  # noqa: BLE001
            logger.error("Monitor %s gagal: %s", ticker, exc)
            print(f"{ticker}: gagal — {exc}")
            summary["failed"].append({"ticker": ticker, "error": str(exc)})
        if index < len(opens) - 1:
            pause_between_requests()

    return summary
