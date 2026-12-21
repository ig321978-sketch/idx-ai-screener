"""Environment and runtime configuration."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent.parent
WATCHLIST_PATH = ROOT_DIR / "watchlist.json"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "").strip()

# Blank or unset env must not override the defaults. Primary is gemini-4-neon;
# gemini-3.5-flash-lite remains the production fallback if the primary call fails.
GEMINI_MODEL = (os.getenv("GEMINI_MODEL") or "").strip() or "gemini-4-neon"
GEMINI_FALLBACK_MODEL = (os.getenv("GEMINI_FALLBACK_MODEL") or "").strip() or "gemini-3.5-flash-lite"
YFINANCE_PERIOD = "6mo"
YFINANCE_INTERVAL = "1d"
REQUEST_SLEEP_SECONDS = 0.3
MAX_GEMINI_CANDIDATES = 7

CATEGORY_BLUECHIP = "BLUECHIP"
CATEGORY_MIDCAP = "MIDCAP_AGGRESSIVE"
WATCHLIST_BLUECHIP_KEY = "liquid_bluechip"
WATCHLIST_MIDCAP_KEY = "midcap_aggressive"

LIQUIDITY_BLUECHIP_IDR = 20_000_000_000
LIQUIDITY_MIDCAP_IDR = 5_000_000_000

NEWS_TIMEOUT_SECONDS = 10
NEWS_TICKER_LIMIT = 5
NEWS_IHSG_LIMIT = 3
NEWS_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format=LOG_FORMAT)
    # Log httpx/httpcore memuat URL lengkap, termasuk token bot Telegram.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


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


def parse_watchlist_category(raw: str | None) -> str:
    """Map CLI/bot category tokens to BLUECHIP or MIDCAP_AGGRESSIVE."""
    token = (raw or "").strip().lower().replace("-", "").replace("_", "")
    if token in {"bluechip", "liquidbluechip", "blue"}:
        return CATEGORY_BLUECHIP
    return CATEGORY_MIDCAP


def watchlist_key_for_category(category: str) -> str:
    if category == CATEGORY_BLUECHIP:
        return WATCHLIST_BLUECHIP_KEY
    return WATCHLIST_MIDCAP_KEY


def liquidity_threshold_idr(category: str) -> float:
    if category == CATEGORY_BLUECHIP:
        return float(LIQUIDITY_BLUECHIP_IDR)
    return float(LIQUIDITY_MIDCAP_IDR)


def category_label(category: str) -> str:
    if category == CATEGORY_BLUECHIP:
        return "[BLUE-CHIP]"
    return "[LAPIS 2 - AGRESIF]"


def _clean_codes(raw: Any) -> list[str]:
    tickers: list[str] = []
    seen: set[str] = set()
    if not isinstance(raw, list):
        return tickers
    for item in raw:
        ticker = normalize_ticker(str(item))
        if ticker and ticker not in seen:
            tickers.append(ticker)
            seen.add(ticker)
    return tickers


def empty_watchlist() -> dict[str, list[str]]:
    return {WATCHLIST_BLUECHIP_KEY: [], WATCHLIST_MIDCAP_KEY: []}


def load_watchlist_groups(path: Path | None = None) -> dict[str, list[str]]:
    """Return categorized watchlist. Legacy flat lists become midcap."""
    target = path or WATCHLIST_PATH
    with target.open(encoding="utf-8") as fh:
        payload = json.load(fh)

    groups = empty_watchlist()
    if isinstance(payload, list):
        groups[WATCHLIST_MIDCAP_KEY] = _clean_codes(payload)
        return groups
    if not isinstance(payload, dict):
        raise ValueError(f"Format watchlist tidak dikenali: {target}")

    if WATCHLIST_BLUECHIP_KEY in payload or WATCHLIST_MIDCAP_KEY in payload:
        groups[WATCHLIST_BLUECHIP_KEY] = _clean_codes(payload.get(WATCHLIST_BLUECHIP_KEY))
        groups[WATCHLIST_MIDCAP_KEY] = _clean_codes(payload.get(WATCHLIST_MIDCAP_KEY))
        blue = set(groups[WATCHLIST_BLUECHIP_KEY])
        groups[WATCHLIST_MIDCAP_KEY] = [
            ticker for ticker in groups[WATCHLIST_MIDCAP_KEY] if ticker not in blue
        ]
        return groups

    legacy = payload.get("tickers") or payload.get("watchlist") or []
    groups[WATCHLIST_MIDCAP_KEY] = _clean_codes(legacy)
    return groups


def load_watchlist(path: Path | None = None) -> list[str]:
    """Flat ticker list, bluechip first, then midcap."""
    groups = load_watchlist_groups(path)
    return list(groups[WATCHLIST_BLUECHIP_KEY]) + list(groups[WATCHLIST_MIDCAP_KEY])


def ticker_category(ticker: str, path: Path | None = None) -> str:
    code = normalize_ticker(ticker)
    groups = load_watchlist_groups(path)
    if code in groups[WATCHLIST_BLUECHIP_KEY]:
        return CATEGORY_BLUECHIP
    if code in groups[WATCHLIST_MIDCAP_KEY]:
        return CATEGORY_MIDCAP
    return CATEGORY_MIDCAP


def save_watchlist_groups(
    groups: dict[str, list[str]], path: Path | None = None
) -> None:
    target = path or WATCHLIST_PATH
    cleaned = empty_watchlist()
    cleaned[WATCHLIST_BLUECHIP_KEY] = _clean_codes(groups.get(WATCHLIST_BLUECHIP_KEY))
    blue = set(cleaned[WATCHLIST_BLUECHIP_KEY])
    cleaned[WATCHLIST_MIDCAP_KEY] = [
        ticker
        for ticker in _clean_codes(groups.get(WATCHLIST_MIDCAP_KEY))
        if ticker not in blue
    ]
    with target.open("w", encoding="utf-8") as fh:
        json.dump(cleaned, fh, indent=2)
        fh.write("\n")


def save_watchlist(tickers: list[str], path: Path | None = None) -> None:
    """Legacy helper: write every code into midcap_aggressive."""
    save_watchlist_groups(
        {WATCHLIST_BLUECHIP_KEY: [], WATCHLIST_MIDCAP_KEY: list(tickers)},
        path=path,
    )


def add_watchlist_ticker(
    ticker: str, category: str = CATEGORY_MIDCAP, path: Path | None = None
) -> dict[str, list[str]]:
    code = normalize_ticker(ticker)
    groups = load_watchlist_groups(path)
    for key in (WATCHLIST_BLUECHIP_KEY, WATCHLIST_MIDCAP_KEY):
        groups[key] = [item for item in groups[key] if item != code]
    groups[watchlist_key_for_category(category)].append(code)
    save_watchlist_groups(groups, path=path)
    return groups


def remove_watchlist_ticker(ticker: str, path: Path | None = None) -> dict[str, list[str]]:
    code = normalize_ticker(ticker)
    groups = load_watchlist_groups(path)
    for key in (WATCHLIST_BLUECHIP_KEY, WATCHLIST_MIDCAP_KEY):
        groups[key] = [item for item in groups[key] if item != code]
    save_watchlist_groups(groups, path=path)
    return groups
