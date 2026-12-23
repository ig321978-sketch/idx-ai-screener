from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from src import portfolio_manager as pm
from src.ai_analyst import REC_BUY_CLOSE, REC_WAIT, candidate_block, fallback_html, recommend_action, trading_plan
from src.config import CATEGORY_BLUECHIP, CATEGORY_MIDCAP
from src.exit_monitor import TRIGGER_TIME_STOP, evaluate_trigger
from src.indicators import compute_indicators
from src.screener import FLAG_NEEDS_VOLUME, FLAG_NO_ENTRY_TRIGGER, classify_tier
from src.swing_rules import atr_stop, risk_targets


def snapshot(**changes):
    row = {
        "ticker": "TEST", "category": CATEGORY_BLUECHIP, "date": "2026-12-22",
        "open": 1000.0, "high": 1032.0, "low": 998.0, "close": 1030.0,
        "pct_change": 3.0, "ema5": 1005.0, "ema20": 980.0, "ma_status": "MOMENTUM_ALIGNED",
        "close_strength_pct": 94.0, "sar_value": 960.0, "sar_just_flipped": False, "atr_pct": 1.9,
        "tx_value_bn": 50.0, "high_5d": 1032.0, "high_10d": 1032.0, "low_5d": 970.0, "score": 5.0,
        "dist_from_ema5_pct": 2.5, "close_strength": 0.94, "upper_shadow_ratio": 0.05,
        "sar_bullish": True, "rsi14": 62.0, "atr14": 20.0, "vol_ratio_20": 1.8,
        "tx_value_idr": 50e9, "breakout_10d": True, "ema20_bounce": False,
    }
    row.update(changes)
    row["tier"], row["flags"] = classify_tier(row)
    return row


@pytest.mark.parametrize(
    "atr, category, distance",
    [
        (10, CATEGORY_BLUECHIP, 15),  # 1.5 ATR, di bawah batas 3%
        (25, CATEGORY_BLUECHIP, 30),  # diperketat ke 3%
        (45, CATEGORY_BLUECHIP, 45),  # tidak lebih dekat dari 1 ATR
        (30, CATEGORY_MIDCAP, 40),  # diperketat ke 4%
    ],
)
def test_atr_stop(atr, category, distance):
    assert atr_stop(1000, atr, category) == pytest.approx(1000 - distance)


def test_targets_are_risk_multiples():
    assert risk_targets(1000, 960) == (1060, 1100)


def test_tier1_needs_volume_and_trigger():
    good = snapshot()
    assert good["tier"] == 1
    assert recommend_action(good)[0] == REC_BUY_CLOSE

    thin = snapshot(vol_ratio_20=1.49)
    assert thin["tier"] == 2 and FLAG_NEEDS_VOLUME in thin["flags"]
    assert recommend_action(thin)[0] == REC_WAIT

    no_trigger = snapshot(breakout_10d=False)
    assert no_trigger["tier"] == 2 and FLAG_NO_ENTRY_TRIGGER in no_trigger["flags"]
    assert recommend_action(no_trigger)[0] == REC_WAIT

    assert snapshot(breakout_10d=False, ema20_bounce=True)["tier"] == 1


@pytest.mark.parametrize(
    "changes", [{"rsi14": 49.9}, {"rsi14": 70.1}, {"ema5": 975.0}, {"ema20": 1031.0}]
)
def test_rejected(changes):
    row = snapshot(**changes)
    assert row["tier"] is None
    assert recommend_action(row)[0] != REC_BUY_CLOSE


def test_plan_and_report_text():
    row = snapshot()
    plan = trading_plan(row)
    assert plan["stop"] == pytest.approx(1000)
    assert plan["rr"] == pytest.approx(1.5)
    for text in (candidate_block(row), fallback_html([row], "uji")):
        assert "EMA20" in text and "breakout high 10 hari" in text and "None" not in text


def frame(closes, volumes=None):
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {"Open": closes - 1, "High": closes + 1, "Low": closes - 2, "Close": closes,
         "Volume": volumes if volumes is not None else np.full(len(closes), 100.0)},
        index=pd.bdate_range("2026-01-01", periods=len(closes)),
    )


def test_breakout_excludes_today_and_volume_ratio():
    flat = [100.0] * 39
    volumes = np.array([100.0] * 39 + [200.0])
    up = compute_indicators(frame(flat + [105.0], volumes), "T")
    assert up["prior_high_10d"] == 101 and up["breakout_10d"]
    assert up["vol_ratio_20"] == pytest.approx(200 / 105)
    assert not compute_indicators(frame(flat + [101.0]), "T")["breakout_10d"]


def test_buy_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(pm, "PORTFOLIO_PATH", tmp_path / "portfolio.json")
    monkeypatch.setattr(pm, "supabase_configured", lambda: False)
    monkeypatch.setattr(pm, "ticker_category", lambda _t: CATEGORY_BLUECHIP)
    monkeypatch.setattr(pm, "last_daily_atr", lambda _t: 10.0)
    auto = pm.open_buy("AAAA", 1000)
    assert (auto["sl_price"], auto["tp1_price"], auto["tp2_price"]) == (985, 1022.5, 1037.5)
    manual = pm.open_buy("BBBB", 1000, sl_price=960)
    assert (manual["sl_price"], manual["tp1_price"], manual["tp2_price"]) == (960, 1060, 1100)
    monkeypatch.setattr(pm, "last_daily_atr", lambda _t: None)
    assert pm.open_buy("CCCC", 1000)["sl_price"] == 970


@pytest.mark.parametrize("days, pnl, expected", [
    (4, 0.0, None), (5, 0.0, TRIGGER_TIME_STOP), (5, -2.5, TRIGGER_TIME_STOP), (5, 2.5, None),
])
def test_time_stop_day_five(days, pnl, expected):
    price = 1000 * (1 + pnl / 100)
    position = {"buy_price": 1000, "sl_price": 960, "tp1_price": 1060, "tp2_price": 1100}
    market = {
        "last_price": price, "highest_price": 1030, "drawdown_from_high_pct": -1, "ema5": 900,
        "day_high": 1030, "upper_shadow_ratio": 0, "rsi14": 55, "pnl_pct": pnl, "holding_days": days,
    }
    moment = datetime(2026, 12, 22, 15, 0, tzinfo=pm.WIB)
    assert evaluate_trigger(position, market, moment) == expected
