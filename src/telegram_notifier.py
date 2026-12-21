"""Send HTML messages to Telegram via the Bot API."""

from __future__ import annotations

import logging

import requests

from src.config import TELEGRAM_CHAT_ID, TELEGRAM_TOKEN, telegram_configured

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
MAX_MESSAGE_LEN = 4000


def _chunks(text: str, size: int = MAX_MESSAGE_LEN) -> list[str]:
    if len(text) <= size:
        return [text]
    parts: list[str] = []
    remaining = text
    while remaining:
        parts.append(remaining[:size])
        remaining = remaining[size:]
    return parts


def send_html(text: str, chat_id: str | None = None) -> bool:
    if not telegram_configured() and not (TELEGRAM_TOKEN and chat_id):
        logger.info("Telegram tidak dikonfigurasi; pesan tidak dikirim")
        return False

    token = TELEGRAM_TOKEN
    target = chat_id or TELEGRAM_CHAT_ID
    if not token or not target:
        logger.info("TELEGRAM_TOKEN atau TELEGRAM_CHAT_ID kosong; lewati kirim")
        return False

    url = TELEGRAM_API.format(token=token)
    ok = True
    for chunk in _chunks(text):
        try:
            response = requests.post(
                url,
                json={
                    "chat_id": target,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=30,
            )
            if response.status_code != 200:
                logger.error("Telegram HTTP %s: %s", response.status_code, response.text)
                ok = False
        except Exception as exc:  # noqa: BLE001
            logger.error("Gagal kirim Telegram: %s", exc)
            ok = False
    return ok
