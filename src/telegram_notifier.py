"""Send HTML messages to Telegram via the Bot API."""

from __future__ import annotations

import html
import logging
import re

import requests

from src.config import TELEGRAM_CHAT_ID, TELEGRAM_TOKEN, telegram_configured

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
MAX_MESSAGE_LEN = 4000

ALLOWED_TAGS = frozenset(
    {
        "b",
        "strong",
        "i",
        "em",
        "u",
        "ins",
        "s",
        "strike",
        "del",
        "a",
        "code",
        "pre",
        "blockquote",
        "tg-spoiler",
        "span",
    }
)
NEWLINE_TAGS = frozenset({"br", "p", "div", "tr", "h1", "h2", "h3", "h4", "h5", "h6"})
LIST_WRAP_TAGS = frozenset({"ul", "ol"})
ENTITY_RE = re.compile(r"&(?:lt|gt|amp|quot|#\d+|#x[0-9A-Fa-f]+);")
TAG_RE = re.compile(
    r"<!--.*?-->|</?\s*>|<\s*(/?)\s*([a-zA-Z][a-zA-Z0-9:-]*)\b([^>]*)>",
    re.DOTALL,
)
HREF_RE = re.compile(
    r"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
    re.IGNORECASE,
)
SAFE_HREF_RE = re.compile(r"^(https?://|tg://)", re.IGNORECASE)
FENCE_RE = re.compile(r"```(?:[a-zA-Z0-9_+-]*)\s*\n?(.*?)```", re.DOTALL)
LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


def _escape_text(text: str) -> str:
    """Escape raw &, <, > while leaving Telegram-supported entities intact."""
    parts: list[str] = []
    last = 0
    for match in ENTITY_RE.finditer(text):
        parts.append(html.escape(text[last : match.start()], quote=False))
        parts.append(match.group(0))
        last = match.end()
    parts.append(html.escape(text[last:], quote=False))
    return "".join(parts)


def _convert_markdown(text: str) -> str:
    """Turn common Markdown leftovers into Telegram HTML or plain text."""
    text = FENCE_RE.sub(lambda match: match.group(1), text)
    text = LINK_RE.sub(r'<a href="\2">\1</a>', text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(.+?)__", r"<b>\1</b>", text)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)
    text = re.sub(r"(?m)^#{1,6}\s+", "", text)
    text = re.sub(r"(?m)^\s*[-*+]\s+", "• ", text)
    text = re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", text)
    return text


def _clean_href(raw_attrs: str) -> str | None:
    match = HREF_RE.search(raw_attrs or "")
    if not match:
        return None
    href = html.unescape(next(group for group in match.groups() if group is not None)).strip()
    if not SAFE_HREF_RE.match(href):
        return None
    return html.escape(href, quote=True)


def _is_spoiler_span(raw_attrs: str) -> bool:
    return bool(re.search(r"""class\s*=\s*['"]tg-spoiler['"]""", raw_attrs or "", re.IGNORECASE))


def _open_tag(name: str, raw_attrs: str) -> str | None:
    if name == "a":
        href = _clean_href(raw_attrs)
        if not href:
            return None
        return f'<a href="{href}">'
    if name == "span":
        if not _is_spoiler_span(raw_attrs):
            return None
        return '<span class="tg-spoiler">'
    if name == "blockquote" and re.search(r"\bexpandable\b", raw_attrs or "", re.IGNORECASE):
        return "<blockquote expandable>"
    return f"<{name}>"


def sanitize_telegram_html(text: str) -> str:
    """Keep Telegram HTML tags, convert unsupported markup, escape raw entities."""
    if not text:
        return ""

    source = _convert_markdown(text.replace("\r\n", "\n").replace("\r", "\n"))
    pieces: list[str] = []
    stack: list[tuple[str, str]] = []
    last = 0

    for match in TAG_RE.finditer(source):
        pieces.append(_escape_text(source[last : match.start()]))
        last = match.end()
        raw = match.group(0)

        if raw.startswith("<!--") or re.fullmatch(r"</?\s*>", raw):
            continue

        closing = bool(match.group(1))
        name = (match.group(2) or "").lower()
        attrs = match.group(3) or ""

        if name in NEWLINE_TAGS:
            if name == "br" or closing or name.startswith("h") or name in {"p", "div", "tr"}:
                pieces.append("\n")
            continue
        if name in LIST_WRAP_TAGS:
            pieces.append("\n")
            continue
        if name == "li":
            pieces.append("\n• " if not closing else "")
            continue
        if name not in ALLOWED_TAGS:
            continue

        if closing:
            for index in range(len(stack) - 1, -1, -1):
                if stack[index][0] == name:
                    while len(stack) > index:
                        open_name, _open = stack.pop()
                        pieces.append(f"</{open_name}>")
                    break
            continue

        opened = _open_tag(name, attrs)
        if opened is None:
            continue
        stack.append((name, opened))
        pieces.append(opened)

    pieces.append(_escape_text(source[last:]))
    while stack:
        open_name, _open = stack.pop()
        pieces.append(f"</{open_name}>")

    cleaned = "".join(pieces)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _split_limit(text: str, size: int) -> int:
    window = text[:size]
    for separator in ("\n\n", "\n", " "):
        index = window.rfind(separator)
        if index >= size // 4:
            return index + (0 if separator == " " else len(separator))
    entity = ENTITY_RE.search(window)
    if entity and entity.start() < size < entity.end():
        return entity.start() or size
    return size


def _chunks(text: str, size: int = MAX_MESSAGE_LEN) -> list[str]:
    if len(text) <= size:
        return [text] if text else []

    parts: list[str] = []
    remaining = text
    reopen: list[str] = []

    while remaining:
        prefix = "".join(reopen)
        budget = size - len(prefix)
        if budget < 32:
            budget = size
            prefix = ""
            reopen = []

        if len(prefix) + len(remaining) <= size:
            parts.append(prefix + remaining)
            break

        cut = _split_limit(remaining, budget)
        chunk_body = remaining[:cut]
        remaining = remaining[cut:]

        # Avoid ending a chunk inside a tag or entity.
        last_lt = chunk_body.rfind("<")
        last_gt = chunk_body.rfind(">")
        if last_lt > last_gt:
            remaining = chunk_body[last_lt:] + remaining
            chunk_body = chunk_body[:last_lt]
        amp = chunk_body.rfind("&")
        semi = chunk_body.rfind(";")
        if amp > semi and ENTITY_RE.match(remaining) is None:
            maybe = chunk_body[amp:] + remaining
            entity = ENTITY_RE.match(maybe)
            if entity:
                remaining = maybe
                chunk_body = chunk_body[:amp]

        def _stack_for(fragment: str) -> list[tuple[str, str]]:
            stack: list[tuple[str, str]] = []
            for match in TAG_RE.finditer(fragment):
                raw = match.group(0)
                if raw.startswith("<!--") or re.fullmatch(r"</?\s*>", raw):
                    continue
                name = (match.group(2) or "").lower()
                if name not in ALLOWED_TAGS:
                    continue
                if match.group(1):
                    if stack and stack[-1][0] == name:
                        stack.pop()
                else:
                    stack.append((name, raw))
            return stack

        open_stack = _stack_for(prefix + chunk_body)
        closer = "".join(f"</{name}>" for name, _open in reversed(open_stack))
        chunk = prefix + chunk_body + closer
        if len(chunk) > size and chunk_body:
            overflow = len(chunk) - size
            remaining = chunk_body[-overflow:] + remaining
            chunk_body = chunk_body[:-overflow]
            open_stack = _stack_for(prefix + chunk_body)
            closer = "".join(f"</{name}>" for name, _open in reversed(open_stack))
            chunk = prefix + chunk_body + closer

        if chunk.strip():
            parts.append(chunk)
        reopen = [open_tag for _name, open_tag in open_stack]
        remaining = remaining.lstrip("\n")

    return parts


def send_html(text: str, chat_id: str | None = None) -> bool:
    if not telegram_configured() and not (TELEGRAM_TOKEN and chat_id):
        logger.info("Telegram tidak dikonfigurasi; pesan tidak dikirim")
        return True

    token = TELEGRAM_TOKEN
    target = chat_id or TELEGRAM_CHAT_ID
    if not token or not target:
        logger.info("TELEGRAM_TOKEN atau TELEGRAM_CHAT_ID kosong; lewati kirim")
        return True

    payload = sanitize_telegram_html(text)
    if not payload:
        logger.error("Pesan Telegram kosong setelah sanitasi HTML")
        return False

    url = TELEGRAM_API.format(token=token)
    ok = True
    for chunk in _chunks(payload):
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
