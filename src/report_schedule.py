"""Penjaga waktu untuk laporan sore terjadwal di GitHub Actions.

GitHub sering menunda jadwal cron. Karena itu workflow dipicu beberapa kali
sebelum 15:25 WIB; run yang datang lebih awal menunggu di sini sampai jamnya.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time as time_module
from collections.abc import Callable
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

WIB = ZoneInfo("Asia/Jakarta")
REPORT_TIME = time(15, 25)
# Lewat jam ini laporan sudah tidak berguna untuk pre-close, tetapi masih
# memakai data hari yang sama. Lewat LATEST_TIME, laporan tidak dikirim.
ON_TIME_UNTIL = time(15, 40)
LATEST_TIME = time(20, 0)
# Lebih awal dari ini berarti run sisa kemarin yang tertunda lewat tengah malam.
MAX_WAIT = timedelta(hours=4)
SLEEP_CHUNK_SECONDS = 60.0


def now_wib() -> datetime:
    return datetime.now(WIB)


def seconds_until_report(moment: datetime) -> float | None:
    """Detik sampai jam laporan (0 = jalankan sekarang), None = lewati run ini."""
    stamp = moment.astimezone(WIB)
    if stamp.weekday() >= 5:
        return None
    target = datetime.combine(stamp.date(), REPORT_TIME, tzinfo=WIB)
    if stamp < target:
        wait = target - stamp
        return wait.total_seconds() if wait <= MAX_WAIT else None
    return 0.0 if stamp.time() <= LATEST_TIME else None


def wait_for_report_time(
    now: Callable[[], datetime] = now_wib,
    sleep: Callable[[float], None] = time_module.sleep,
) -> bool:
    """Tunggu sampai jam laporan. False jika run ini harus dilewati."""
    remaining = seconds_until_report(now())
    if remaining:
        logger.info("Menunggu %.0f menit sampai 15:25 WIB", remaining / 60)
    while remaining:
        sleep(min(remaining, SLEEP_CHUNK_SECONDS))
        remaining = seconds_until_report(now())
    return remaining is not None


def latest_data_date(rows: list[dict[str, Any]]) -> str | None:
    dates = [str(row["date"]) for row in rows if row.get("date")]
    return max(dates) if dates else None


def report_header_html(data_date: str | None, moment: datetime, scheduled: bool) -> str:
    stamp = moment.astimezone(WIB)
    lines = [
        f"<b>Data harga:</b> {data_date or 'tidak tersedia'} "
        f"(dibuat {stamp.strftime('%Y-%m-%d %H:%M')} WIB)"
    ]
    if scheduled and stamp.time() > ON_TIME_UNTIL:
        lines.append(
            "⚠️ Laporan ini terlambat dari jadwal 15:25 WIB. "
            "Cek harga terbaru sebelum mengambil keputusan."
        )
    return "\n".join(lines)


def no_data_today_html(data_date: str | None, moment: datetime) -> str:
    today = moment.astimezone(WIB).strftime("%Y-%m-%d")
    return (
        "<b>Laporan sore</b>\n"
        f"Tidak ada data perdagangan untuk hari ini ({today}). "
        "Kemungkinan bursa libur atau data Yahoo belum diperbarui.\n"
        f"Data terakhir: {data_date or 'tidak tersedia'}. "
        "Tidak ada rekomendasi yang dikirim supaya Anda tidak memakai data lama."
    )


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["check", "wait"])
    args = parser.parse_args(argv)
    if args.command == "check":
        run = seconds_until_report(now_wib()) is not None
    else:
        run = wait_for_report_time()
    if not run:
        logger.info("Di luar waktu laporan sore; run ini dilewati tanpa mengirim laporan")
    output = os.getenv("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"run={'true' if run else 'false'}\n")
            handle.write(f"date={now_wib().strftime('%Y-%m-%d')}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
