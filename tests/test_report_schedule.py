from datetime import datetime, timedelta

import pytest

import main
from src import report_schedule as rs


def wib(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=rs.WIB)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (wib(22, 0, 59), None),  # run Senin yang tertunda sampai lewat tengah malam
        (wib(22, 11, 24), None),
        (wib(22, 11, 37), 228 * 60),
        (wib(22, 15, 25), 0),
        (wib(22, 16, 30), 0),
        (wib(22, 20, 1), None),
        (wib(26, 15, 25), None),  # Sabtu
    ],
)
def test_seconds_until_report(moment, expected):
    assert rs.seconds_until_report(moment) == expected


def test_wait_ends_at_report_time():
    clock = [wib(22, 15, 20)]

    def sleep(seconds):
        clock[0] += timedelta(seconds=seconds)

    assert rs.wait_for_report_time(now=lambda: clock[0], sleep=sleep)
    assert clock[0] == wib(22, 15, 25)


@pytest.fixture
def scan(monkeypatch):
    sent = []

    def run(dates, now, scheduled=True, ok=True, dry_run=False):
        rows = [{"ticker": f"T{i}", "date": d} for i, d in enumerate(dates)]
        monkeypatch.setattr(main, "load_positions", lambda: [])
        monkeypatch.setattr(main, "load_watchlist", lambda: [])
        monkeypatch.setattr(
            main,
            "screen_watchlist",
            lambda _w: {"analyzed": rows, "candidates": rows, "selected": rows, "failed": []},
        )
        monkeypatch.setattr(main, "now_wib", lambda: now)
        monkeypatch.setattr(main, "fetch_ihsg_news", lambda: [])
        monkeypatch.setattr(main, "attach_news", lambda items: items)
        monkeypatch.setattr(main, "format_indicator_table", lambda row: row["ticker"])
        monkeypatch.setattr(
            main, "run_ai", lambda items, **_k: ("<b>" + ",".join(r["ticker"] for r in items) + "</b>", True)
        )
        monkeypatch.setattr(main, "log_signals", lambda *a, **k: None)
        monkeypatch.setattr(main, "send_html", lambda text: sent.append(text) or ok)
        return main.handle_scan(dry_run=dry_run, scheduled=scheduled), sent

    return run


def test_scheduled_old_data_sends_notice_only(scan):
    code, sent = scan(["2026-12-23"], wib(24, 15, 26))
    assert code == 0 and len(sent) == 1
    assert "Tidak ada data perdagangan" in sent[0] and "T0" not in sent[0]


def test_scheduled_drops_stale_ticker(scan):
    code, sent = scan(["2026-12-22", "2026-12-18"], wib(22, 15, 26))
    assert code == 0 and "T0" in sent[0] and "T1" not in sent[0]
    assert "2026-12-22" in sent[0] and "terlambat" not in sent[0]


def test_late_report_is_labelled(scan):
    _, sent = scan(["2026-12-22"], wib(22, 17, 0))
    assert "terlambat" in sent[0]


def test_failed_send_returns_error_so_next_run_retries(scan):
    assert scan(["2026-12-22"], wib(22, 15, 26), ok=False)[0] == 1
    assert scan(["2026-12-21"], wib(22, 15, 26), ok=False)[0] == 1


def test_manual_scan_keeps_old_data_and_dry_run_sends_nothing(scan):
    _, sent = scan(["2026-12-21"], wib(22, 7), scheduled=False)
    assert "T0" in sent[0]
    sent.clear()
    scan(["2026-12-21"], wib(22, 15, 26), dry_run=True)
    assert sent == []


def test_scheduled_without_any_data_fails_without_sending(scan):
    assert scan([], wib(22, 15, 26)) == (1, [])
