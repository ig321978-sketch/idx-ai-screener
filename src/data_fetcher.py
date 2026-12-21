"""Download daily OHLCV from Yahoo Finance via yfinance."""

from __future__ import annotations

import logging
import time
from typing import Any

import pandas as pd
import yfinance as yf

from src.config import (
    REQUEST_SLEEP_SECONDS,
    YFINANCE_INTERVAL,
    YFINANCE_PERIOD,
    normalize_ticker,
    yahoo_symbol,
)

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
RETRY_SLEEP_SECONDS = 1.5


def _flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = [str(col[0]) for col in df.columns]
    return df


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    frame = _flatten_columns(df)
    rename = {}
    for col in frame.columns:
        key = str(col).strip().lower()
        mapping = {
            "open": "Open",
            "high": "High",
            "low": "Low",
            "close": "Close",
            "adj close": "Adj Close",
            "volume": "Volume",
        }
        if key in mapping:
            rename[col] = mapping[key]
    frame = frame.rename(columns=rename)
    keep = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in frame.columns]
    frame = frame[keep].copy()
    frame = frame.dropna(how="all")
    if getattr(frame.index, "tz", None) is not None:
        frame.index = frame.index.tz_convert("Asia/Jakarta").tz_localize(None)
    return frame


def fetch_ohlcv(
    ticker: str,
    retries: int = MAX_RETRIES,
    period: str | None = None,
    interval: str | None = None,
) -> pd.DataFrame:
    """Fetch OHLCV bars. Defaults stay 6mo/1d for the buy screener. Auto-appends .JK."""
    code = normalize_ticker(ticker)
    symbol = yahoo_symbol(code)
    resolved_period = period or YFINANCE_PERIOD
    resolved_interval = interval or YFINANCE_INTERVAL
    last_error: Exception | None = None

    for attempt in range(1, retries + 1):
        try:
            logger.info(
                "Mengunduh %s period=%s interval=%s (percobaan %s/%s)",
                symbol,
                resolved_period,
                resolved_interval,
                attempt,
                retries,
            )
            raw = yf.download(
                symbol,
                period=resolved_period,
                interval=resolved_interval,
                auto_adjust=False,
                progress=False,
                threads=False,
            )
            if raw is None or raw.empty:
                history = yf.Ticker(symbol).history(
                    period=resolved_period,
                    interval=resolved_interval,
                    auto_adjust=False,
                )
                raw = history
            if raw is None or raw.empty:
                raise RuntimeError(f"yfinance mengembalikan data kosong untuk {symbol}")
            frame = _normalize_ohlcv(raw)
            if frame.empty or "Close" not in frame.columns:
                raise RuntimeError(f"OHLCV tidak valid untuk {symbol}")
            logger.info("%s: %s bar (%s)", symbol, len(frame), resolved_interval)
            return frame
        except Exception as exc:  # noqa: BLE001 - keep scan alive
            last_error = exc
            logger.warning("Gagal unduh %s: %s", symbol, exc)
            if attempt < retries:
                time.sleep(RETRY_SLEEP_SECONDS * attempt)

    raise RuntimeError(f"Tidak bisa mengunduh {symbol}: {last_error}")


def ticker_exists(ticker: str) -> bool:
    """Return True if Yahoo Finance has recent daily data for the code."""
    try:
        frame = fetch_ohlcv(ticker, retries=2)
        return not frame.empty
    except Exception as exc:  # noqa: BLE001
        logger.warning("Validasi ticker %s gagal: %s", ticker, exc)
        return False


def pause_between_requests() -> None:
    time.sleep(REQUEST_SLEEP_SECONDS)


def fetch_many(tickers: list[str]) -> dict[str, pd.DataFrame | Exception]:
    results: dict[str, Any] = {}
    for i, ticker in enumerate(tickers):
        code = normalize_ticker(ticker)
        try:
            results[code] = fetch_ohlcv(code)
        except Exception as exc:  # noqa: BLE001
            logger.error("Lewati %s: %s", code, exc)
            results[code] = exc
        if i < len(tickers) - 1:
            pause_between_requests()
    return results
