"""Environment and runtime configuration."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent.parent
WATCHLIST_PATH = ROOT_DIR / "watchlist.json"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "").strip()

GEMINI_MODEL = "gemini-3.5-flash-lite"
YFINANCE_PERIOD = "6mo"
YFINANCE_INTERVAL = "1d"
REQUEST_SLEEP_SECONDS = 0.3
MAX_GEMINI_CANDIDATES = 7

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format=LOG_FORMAT)


def normalize_ticker(code: str) -> str:
    """Return a plain IDX code without the .JK suffix."""
    ticker = (code or "").strip().upper()
    if ticker.endswith(".JK"):
        ticker = ticker[:-3]
    return ticker


def yahoo_symbol(code: str) -> str:
    """Append .JK when the caller omitted the Yahoo suffix."""
    ticker = normalize_ticker(code)
    return f"{ticker}.JK" if ticker else ""


def gemini_configured() -> bool:
    return bool(GEMINI_API_KEY)


def telegram_configured() -> bool:
    return bool(TELEGRAM_TOKEN and TELEGRAM_CHAT_ID)


def supabase_configured() -> bool:
    return bool(SUPABASE_URL and SUPABASE_KEY)


def load_watchlist(path: Path | None = None) -> list[str]:
    target = path or WATCHLIST_PATH
    with target.open(encoding="utf-8") as fh:
        payload = json.load(fh)
    if isinstance(payload, list):
        raw = payload
    elif isinstance(payload, dict):
        raw = payload.get("tickers") or payload.get("watchlist") or []
    else:
        raise ValueError(f"Format watchlist tidak dikenali: {target}")
    tickers: list[str] = []
    seen: set[str] = set()
    for item in raw:
        ticker = normalize_ticker(str(item))
        if ticker and ticker not in seen:
            tickers.append(ticker)
            seen.add(ticker)
    return tickers


def save_watchlist(tickers: list[str], path: Path | None = None) -> None:
    target = path or WATCHLIST_PATH
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in tickers:
        ticker = normalize_ticker(item)
        if ticker and ticker not in seen:
            cleaned.append(ticker)
            seen.add(ticker)
    with target.open("w", encoding="utf-8") as fh:
        json.dump({"tickers": cleaned}, fh, indent=2)
        fh.write("\n")
