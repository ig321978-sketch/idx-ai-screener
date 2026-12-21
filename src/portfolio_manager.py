"""Local portfolio.json with optional Supabase sync for OPEN positions."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.config import (
    CATEGORY_BLUECHIP,
    CATEGORY_MIDCAP,
    ROOT_DIR,
    SUPABASE_KEY,
    SUPABASE_URL,
    normalize_ticker,
    supabase_configured,
    ticker_category,
)
from src.data_fetcher import fetch_ohlcv

logger = logging.getLogger(__name__)

WIB = ZoneInfo("Asia/Jakarta")
PORTFOLIO_PATH = ROOT_DIR / "portfolio.json"
STATUS_OPEN = "OPEN"
STATUS_CLOSED = "CLOSED"
TABLE_NAME = "active_positions"

SL_PCT_BLUECHIP = 0.03
SL_PCT_MIDCAP = 0.04
SL_TIGHTEST_PCT = 0.02
TP1_PCT_BLUECHIP = 0.04
TP1_PCT_MIDCAP = 0.06
TP2_PCT_BLUECHIP = 0.08
TP2_PCT_MIDCAP = 0.10

POSITION_FIELDS = (
    "ticker",
    "category",
    "buy_price",
    "buy_date",
    "sl_price",
    "tp1_price",
    "tp2_price",
    "highest_price",
    "tp1_notified",
    "tp2_notified",
    "last_alert_type",
    "last_alert_at",
    "status",
)


def now_wib() -> datetime:
    return datetime.now(WIB)


def today_wib() -> str:
    return now_wib().strftime("%Y-%m-%d")


def iso_wib(moment: datetime | None = None) -> str:
    stamp = moment or now_wib()
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=WIB)
    else:
        stamp = stamp.astimezone(WIB)
    return stamp.isoformat(timespec="seconds")


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    token = str(value or "").strip().lower()
    return token in {"1", "true", "t", "yes", "y"}


def empty_portfolio() -> dict[str, list[dict[str, Any]]]:
    return {"positions": []}


def _normalize_position(raw: dict[str, Any]) -> dict[str, Any] | None:
    ticker = normalize_ticker(str(raw.get("ticker") or ""))
    if not ticker:
        return None
    buy_price = _as_float(raw.get("buy_price"))
    sl_price = _as_float(raw.get("sl_price"))
    tp1_price = _as_float(raw.get("tp1_price"))
    tp2_price = _as_float(raw.get("tp2_price"))
    highest = _as_float(raw.get("highest_price"))
    if buy_price is None or buy_price <= 0:
        return None
    category = str(raw.get("category") or ticker_category(ticker) or CATEGORY_MIDCAP)
    if category not in {CATEGORY_BLUECHIP, CATEGORY_MIDCAP}:
        category = CATEGORY_MIDCAP
    status = str(raw.get("status") or STATUS_OPEN).upper()
    if status not in {STATUS_OPEN, STATUS_CLOSED}:
        status = STATUS_OPEN
    buy_date = str(raw.get("buy_date") or today_wib())[:10]
    position = {
        "ticker": ticker,
        "category": category,
        "buy_price": buy_price,
        "buy_date": buy_date,
        "sl_price": sl_price if sl_price is not None else buy_price,
        "tp1_price": tp1_price if tp1_price is not None else buy_price,
        "tp2_price": tp2_price if tp2_price is not None else buy_price,
        "highest_price": highest if highest is not None else buy_price,
        "tp1_notified": _as_bool(raw.get("tp1_notified")),
        "tp2_notified": _as_bool(raw.get("tp2_notified")),
        "last_alert_type": raw.get("last_alert_type") or None,
        "last_alert_at": raw.get("last_alert_at") or None,
        "status": status,
    }
    if raw.get("id") is not None:
        position["id"] = raw.get("id")
    return position


def _read_local(path: Path | None = None) -> list[dict[str, Any]]:
    target = path or PORTFOLIO_PATH
    if not target.exists():
        return []
    try:
        with target.open(encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("Gagal membaca %s: %s", target, exc)
        return []
    rows: list[Any]
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("positions") or []
    else:
        return []
    positions: list[dict[str, Any]] = []
    for item in rows:
        if isinstance(item, dict):
            normalized = _normalize_position(item)
            if normalized:
                positions.append(normalized)
    return positions


def _write_local(positions: list[dict[str, Any]], path: Path | None = None) -> None:
    target = path or PORTFOLIO_PATH
    payload = {"positions": [_public_position(item) for item in positions]}
    with target.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")


def _public_position(position: dict[str, Any]) -> dict[str, Any]:
    row = {field: position.get(field) for field in POSITION_FIELDS}
    if position.get("id") is not None:
        row["id"] = position.get("id")
    return row


def _client():
    from supabase import create_client

    return create_client(SUPABASE_URL, SUPABASE_KEY)


def _fetch_remote() -> list[dict[str, Any]] | None:
    if not supabase_configured():
        return None
    try:
        response = _client().table(TABLE_NAME).select("*").execute()
        rows = response.data or []
        positions: list[dict[str, Any]] = []
        for item in rows:
            if isinstance(item, dict):
                normalized = _normalize_position(item)
                if normalized:
                    positions.append(normalized)
        logger.info("Memuat %s posisi dari Supabase %s", len(positions), TABLE_NAME)
        return positions
    except Exception as exc:  # noqa: BLE001
        logger.error("Gagal membaca Supabase %s: %s", TABLE_NAME, exc)
        return None


def _remote_payload(position: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "ticker": position["ticker"],
        "category": position["category"],
        "buy_price": position["buy_price"],
        "buy_date": position["buy_date"],
        "sl_price": position["sl_price"],
        "tp1_price": position["tp1_price"],
        "tp2_price": position["tp2_price"],
        "highest_price": position["highest_price"],
        "tp1_notified": bool(position.get("tp1_notified")),
        "tp2_notified": bool(position.get("tp2_notified")),
        "last_alert_type": position.get("last_alert_type"),
        "last_alert_at": position.get("last_alert_at"),
        "status": position["status"],
        "updated_at": iso_wib(),
    }
    return payload


def _sync_remote(positions: list[dict[str, Any]]) -> None:
    if not supabase_configured():
        return
    try:
        client = _client()
        for position in positions:
            payload = _remote_payload(position)
            remote_id = position.get("id")
            if remote_id is not None:
                client.table(TABLE_NAME).update(payload).eq("id", remote_id).execute()
                continue
            existing = (
                client.table(TABLE_NAME)
                .select("id")
                .eq("ticker", position["ticker"])
                .eq("status", STATUS_OPEN)
                .execute()
            )
            rows = existing.data or []
            if position["status"] == STATUS_OPEN and rows:
                remote_id = rows[0]["id"]
                position["id"] = remote_id
                client.table(TABLE_NAME).update(payload).eq("id", remote_id).execute()
            else:
                inserted = client.table(TABLE_NAME).insert(payload).execute()
                data = inserted.data or []
                if data and data[0].get("id") is not None:
                    position["id"] = data[0]["id"]
        logger.info("Sinkron %s posisi ke Supabase %s", len(positions), TABLE_NAME)
    except Exception as exc:  # noqa: BLE001
        logger.error("Gagal menulis Supabase %s: %s", TABLE_NAME, exc)


def load_positions(path: Path | None = None) -> list[dict[str, Any]]:
    """Load positions. Prefer Supabase when configured so Actions sees bot /beli."""
    local = _read_local(path)
    remote = _fetch_remote()
    if remote is None:
        return local
    if remote:
        _write_local(remote, path)
        return remote
    if local:
        _sync_remote(local)
        _write_local(local, path)
        return local
    return []


def save_positions(positions: list[dict[str, Any]], path: Path | None = None) -> None:
    cleaned: list[dict[str, Any]] = []
    for item in positions:
        normalized = _normalize_position(item)
        if normalized:
            if item.get("id") is not None:
                normalized["id"] = item.get("id")
            cleaned.append(normalized)
    _sync_remote(cleaned)
    _write_local(cleaned, path)


def open_positions(positions: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    rows = positions if positions is not None else load_positions()
    return [item for item in rows if item.get("status") == STATUS_OPEN]


def find_open(ticker: str, positions: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    code = normalize_ticker(ticker)
    for item in open_positions(positions):
        if item["ticker"] == code:
            return item
    return None


def last_daily_low(ticker: str) -> float | None:
    try:
        frame = fetch_ohlcv(ticker)
        if frame is None or frame.empty:
            return None
        return float(frame["Low"].iloc[-1])
    except Exception as exc:  # noqa: BLE001
        logger.warning("Tidak bisa mengambil low harian %s: %s", ticker, exc)
        return None


def default_sl_price(buy_price: float, category: str, daily_low: float | None) -> float:
    """Default SL: -3% bluechip / -4% midcap, or last daily low if tighter but not tighter than -2%."""
    sl_pct = SL_PCT_BLUECHIP if category == CATEGORY_BLUECHIP else SL_PCT_MIDCAP
    default_sl = buy_price * (1.0 - sl_pct)
    tightest = buy_price * (1.0 - SL_TIGHTEST_PCT)
    if daily_low is None or daily_low <= 0:
        return round(default_sl, 4)
    if daily_low > default_sl:
        return round(min(daily_low, tightest), 4)
    return round(default_sl, 4)


def default_targets(buy_price: float, category: str) -> tuple[float, float]:
    if category == CATEGORY_BLUECHIP:
        tp1 = buy_price * (1.0 + TP1_PCT_BLUECHIP)
        tp2 = buy_price * (1.0 + TP2_PCT_BLUECHIP)
    else:
        tp1 = buy_price * (1.0 + TP1_PCT_MIDCAP)
        tp2 = buy_price * (1.0 + TP2_PCT_MIDCAP)
    return round(tp1, 4), round(tp2, 4)


def open_buy(
    ticker: str,
    buy_price: float,
    sl_price: float | None = None,
    tp1_price: float | None = None,
    buy_date: str | None = None,
) -> dict[str, Any]:
    code = normalize_ticker(ticker)
    if not code:
        raise ValueError("Kode saham kosong")
    if buy_price <= 0:
        raise ValueError("Harga beli harus lebih dari 0")
    positions = load_positions()
    if find_open(code, positions):
        raise ValueError(f"{code} masih OPEN. Jual dulu dengan /jual {code}.")

    category = ticker_category(code)
    daily_low = last_daily_low(code) if sl_price is None else None
    resolved_sl = (
        float(sl_price) if sl_price is not None else default_sl_price(buy_price, category, daily_low)
    )
    default_tp1, default_tp2 = default_targets(buy_price, category)
    resolved_tp1 = float(tp1_price) if tp1_price is not None else default_tp1
    resolved_tp2 = default_tp2
    if resolved_tp2 <= resolved_tp1:
        resolved_tp2 = round(resolved_tp1 * 1.02, 4)

    position = {
        "ticker": code,
        "category": category,
        "buy_price": float(buy_price),
        "buy_date": (buy_date or today_wib())[:10],
        "sl_price": resolved_sl,
        "tp1_price": resolved_tp1,
        "tp2_price": resolved_tp2,
        "highest_price": float(buy_price),
        "tp1_notified": False,
        "tp2_notified": False,
        "last_alert_type": None,
        "last_alert_at": None,
        "status": STATUS_OPEN,
    }
    positions.append(position)
    save_positions(positions)
    logger.info("Posisi OPEN %s @ %s", code, buy_price)
    return position


def close_position(ticker: str) -> dict[str, Any]:
    code = normalize_ticker(ticker)
    positions = load_positions()
    target = find_open(code, positions)
    if target is None:
        raise ValueError(f"{code} tidak ada di posisi OPEN.")
    target["status"] = STATUS_CLOSED
    save_positions(positions)
    logger.info("Posisi CLOSED %s", code)
    return target


def update_stop(ticker: str, sl_price: float) -> dict[str, Any]:
    code = normalize_ticker(ticker)
    if sl_price <= 0:
        raise ValueError("Harga SL harus lebih dari 0")
    positions = load_positions()
    target = find_open(code, positions)
    if target is None:
        raise ValueError(f"{code} tidak ada di posisi OPEN.")
    target["sl_price"] = float(sl_price)
    save_positions(positions)
    logger.info("SL %s diubah ke %s", code, sl_price)
    return target


def replace_position(updated: dict[str, Any]) -> None:
    positions = load_positions()
    replaced = False
    code = normalize_ticker(str(updated.get("ticker") or ""))
    for index, item in enumerate(positions):
        same_id = updated.get("id") is not None and item.get("id") == updated.get("id")
        same_open = item.get("ticker") == code and item.get("status") == STATUS_OPEN
        if same_id or same_open:
            merged = deepcopy(item)
            merged.update(updated)
            positions[index] = merged
            replaced = True
            break
    if not replaced:
        positions.append(updated)
    save_positions(positions)


def format_position_line(position: dict[str, Any]) -> str:
    return (
        f"{position['ticker']} [{position['category']}] "
        f"beli {position['buy_price']:.2f} tgl {position['buy_date']} "
        f"SL {position['sl_price']:.2f} TP1 {position['tp1_price']:.2f} "
        f"TP2 {position['tp2_price']:.2f} high {position['highest_price']:.2f} "
        f"{position['status']}"
    )


def format_portfolio_summary(positions: list[dict[str, Any]] | None = None) -> str:
    rows = open_positions(positions)
    lines = ["=== Portofolio aktif ==="]
    if not rows:
        lines.append("Tidak ada posisi OPEN.")
        return "\n".join(lines)
    lines.append(f"{len(rows)} posisi OPEN:")
    for item in rows:
        lines.append(f"- {format_position_line(item)}")
    return "\n".join(lines)


def format_portfolio_html(positions: list[dict[str, Any]] | None = None) -> str:
    rows = open_positions(positions)
    lines = ["<b>Portofolio aktif</b>"]
    if not rows:
        lines.append("Tidak ada posisi OPEN.")
        return "\n".join(lines)
    lines.append(f"{len(rows)} posisi OPEN:")
    for item in rows:
        lines.append(
            f"• <b>{item['ticker']}</b> <code>{item['category']}</code> "
            f"beli <code>{item['buy_price']:.2f}</code> "
            f"SL <code>{item['sl_price']:.2f}</code> "
            f"TP1 <code>{item['tp1_price']:.2f}</code> "
            f"TP2 <code>{item['tp2_price']:.2f}</code>"
        )
    return "\n".join(lines)
