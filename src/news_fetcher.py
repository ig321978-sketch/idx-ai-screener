"""Google News RSS headlines for IDX tickers and IHSG."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import quote_plus

import requests

from src.config import (
    NEWS_IHSG_LIMIT,
    NEWS_TICKER_LIMIT,
    NEWS_TIMEOUT_SECONDS,
    NEWS_USER_AGENT,
    REQUEST_SLEEP_SECONDS,
    normalize_ticker,
)

logger = logging.getLogger(__name__)

TICKER_NEWS_URL = (
    "https://news.google.com/rss/search?q=saham+{query}+when:5d"
    "&hl=id&gl=ID&ceid=ID:id"
)
IHSG_NEWS_URL = (
    "https://news.google.com/rss/search?q=IHSG+hari+ini+when:2d"
    "&hl=id&gl=ID&ceid=ID:id"
)


def _headers() -> dict[str, str]:
    return {
        "User-Agent": NEWS_USER_AGENT,
        "Accept": "application/rss+xml, application/xml, text/xml, */*",
        "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
    }


def _text(node: ET.Element | None) -> str:
    if node is None or node.text is None:
        return ""
    return node.text.strip()


def _parse_items(xml_text: str, limit: int) -> list[dict[str, str]]:
    root = ET.fromstring(xml_text)
    items: list[dict[str, str]] = []
    for item in root.findall(".//item"):
        title = _text(item.find("title"))
        source_node = item.find("source")
        source = _text(source_node)
        if not source and " - " in title:
            source = title.rsplit(" - ", 1)[-1].strip()
        pub_date = _text(item.find("pubDate"))
        if not title:
            continue
        items.append({"title": title, "source": source, "pubDate": pub_date})
        if len(items) >= limit:
            break
    return items


def fetch_rss(url: str, limit: int) -> list[dict[str, str]]:
    """Fetch and parse RSS. Failures return [] and never raise to the caller."""
    try:
        response = requests.get(
            url,
            headers=_headers(),
            timeout=NEWS_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        items = _parse_items(response.text, limit=limit)
        logger.info("RSS %s item dari %s", len(items), url)
        return items
    except Exception as exc:  # noqa: BLE001 - RSS must not stop the pipeline
        logger.warning("RSS gagal (%s): %s", url, exc)
        return []


def fetch_ticker_news(ticker: str, limit: int = NEWS_TICKER_LIMIT) -> list[dict[str, str]]:
    code = normalize_ticker(ticker)
    if not code:
        return []
    url = TICKER_NEWS_URL.format(query=quote_plus(code))
    return fetch_rss(url, limit=max(3, min(limit, 5)))


def fetch_ihsg_news(limit: int = NEWS_IHSG_LIMIT) -> list[dict[str, str]]:
    return fetch_rss(IHSG_NEWS_URL, limit=limit)


def attach_news(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fetch 5-day Google News for each candidate. Isolated per ticker."""
    from src.data_fetcher import pause_between_requests

    attached: list[dict[str, Any]] = []
    for i, row in enumerate(rows):
        snapshot = dict(row)
        ticker = str(snapshot.get("ticker") or "")
        try:
            snapshot["news"] = fetch_ticker_news(ticker)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Berita %s gagal: %s", ticker, exc)
            snapshot["news"] = []
        attached.append(snapshot)
        if i < len(rows) - 1:
            pause_between_requests()
    return attached


def format_news_lines(items: list[dict[str, str]] | None) -> list[str]:
    if not items:
        return ["(tidak ada berita)"]
    lines: list[str] = []
    for item in items:
        title = item.get("title") or ""
        source = item.get("source") or "-"
        pub = item.get("pubDate") or "-"
        lines.append(f"- {title} | {source} | {pub}")
    return lines


def pause_between_news() -> None:
    import time

    time.sleep(REQUEST_SLEEP_SECONDS)
