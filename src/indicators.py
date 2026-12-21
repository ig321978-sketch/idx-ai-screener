"""Hand-written technical indicators aligned with TradingView / Chartbit.

RSI uses Wilder smoothing. Parabolic SAR uses Wilder/TradingView rules
(AF start 0.02, increment 0.02, max 0.20). SMA and volume MA are simple
rolling means. pandas-ta is not used.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

MIN_BARS = 30

MA_GOLDEN_CROSS = "GOLDEN_CROSS"
MA_BULLISH_ALIGNED = "BULLISH_ALIGNED"
MA_BREAKOUT_MA = "BREAKOUT_MA"
MA_BEARISH = "BEARISH"
MA_CONSOLIDATION = "CONSOLIDATION"


def sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(window=period, min_periods=period).mean()


def rsi_wilder(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder RSI.

    First average gain/loss is the SMA of the first `period` changes.
    Subsequent values: avg = (prev_avg * (period - 1) + current) / period.
    """
    values = close.astype(float).to_numpy()
    n = len(values)
    rsi = np.full(n, np.nan)
    if n <= period:
        return pd.Series(rsi, index=close.index)

    deltas = np.diff(values)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)

    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))
    rsi[period] = _rsi_from_avgs(avg_gain, avg_loss)

    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        rsi[i + 1] = _rsi_from_avgs(avg_gain, avg_loss)

    return pd.Series(rsi, index=close.index)


def _rsi_from_avgs(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def parabolic_sar(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    step: float = 0.02,
    max_step: float = 0.20,
) -> pd.Series:
    """Parabolic SAR using TradingView / Wilder rules.

    Initialization uses the first two bars: if close[1] > close[0] the first
    computed SAR is bullish (SAR below price). SAR on bar 0 is NaN.
    """
    highs = high.astype(float).to_numpy()
    lows = low.astype(float).to_numpy()
    closes = close.astype(float).to_numpy()
    n = len(closes)
    sar = np.full(n, np.nan)
    if n < 2:
        return pd.Series(sar, index=close.index)

    uptrend = bool(closes[1] > closes[0])
    if uptrend:
        ep = highs[1]
        prev_sar = lows[0]
        prev_ep = highs[0]
    else:
        ep = lows[1]
        prev_sar = highs[0]
        prev_ep = lows[0]

    af = step
    sar[1] = prev_sar + step * (prev_ep - prev_sar)
    # Clamp the first SAR to the first bar extreme, matching typical starts.
    if uptrend:
        sar[1] = min(sar[1], lows[0])
    else:
        sar[1] = max(sar[1], highs[0])

    for i in range(2, n):
        first_trend_bar = False
        current = sar[i - 1] + af * (ep - sar[i - 1])

        if uptrend:
            if current > lows[i]:
                first_trend_bar = True
                uptrend = False
                current = max(ep, highs[i])
                ep = lows[i]
                af = step
        else:
            if current < highs[i]:
                first_trend_bar = True
                uptrend = True
                current = min(ep, lows[i])
                ep = highs[i]
                af = step

        if not first_trend_bar:
            if uptrend:
                if highs[i] > ep:
                    ep = highs[i]
                    af = min(af + step, max_step)
            else:
                if lows[i] < ep:
                    ep = lows[i]
                    af = min(af + step, max_step)

        if uptrend:
            current = min(current, lows[i - 1])
            if i > 1:
                current = min(current, lows[i - 2])
        else:
            current = max(current, highs[i - 1])
            if i > 1:
                current = max(current, highs[i - 2])

        sar[i] = current

    return pd.Series(sar, index=close.index)


def classify_ma_status(
    close: float,
    ma10: float,
    ma20: float,
    ma10_prev: float,
    ma20_prev: float,
) -> str:
    """Classify moving-average structure.

    GOLDEN_CROSS: MA10 crossed above MA20 on this bar
        (ma10_prev <= ma20_prev and ma10 > ma20).
    BULLISH_ALIGNED: close > ma10 > ma20.
    BREAKOUT_MA: close > ma10 and close > ma20, ma10 < ma20, and ma10 is
        rising (ma10 > ma10_prev), so MA10 is approaching MA20 from below.
    GOLDEN_CROSS has priority, then BULLISH_ALIGNED, then BREAKOUT_MA.
    BEARISH: close < ma20, or ma10 < ma20 with weak structure.
    CONSOLIDATION: remaining mixed cases (for example close >= ma20 while
        MA10 is still below MA20 and not rising).
    """
    if ma10_prev <= ma20_prev and ma10 > ma20:
        return MA_GOLDEN_CROSS
    if close > ma10 > ma20:
        return MA_BULLISH_ALIGNED
    if close > ma10 and close > ma20 and ma10 < ma20 and ma10 > ma10_prev:
        return MA_BREAKOUT_MA
    if close < ma20 or ma10 < ma20:
        return MA_BEARISH
    return MA_CONSOLIDATION


def upper_shadow_ratio(open_: float, high: float, low: float, close: float) -> float:
    span = high - low
    if span == 0:
        return 0.0
    return (high - max(open_, close)) / span


def _safe_float(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if np.isnan(number):
        return None
    return number


def compute_indicators(
    df: pd.DataFrame, ticker: str, category: str | None = None
) -> dict[str, Any]:
    """Return the latest indicator snapshot for one ticker.

    high_20d / low_20d use the last 20 completed bars including the latest bar.
    tx_value_idr is close * volume; tx_value_bn is that value in billions, 2 d.p.
    """
    if df is None or df.empty:
        raise ValueError(f"{ticker}: data kosong")

    frame = df.copy()
    frame.columns = [str(c).strip().title() for c in frame.columns]
    required = {"Open", "High", "Low", "Close", "Volume"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"{ticker}: kolom hilang {sorted(missing)}")

    frame = frame.dropna(subset=["Open", "High", "Low", "Close"])
    if len(frame) < MIN_BARS:
        raise ValueError(f"{ticker}: data tidak cukup ({len(frame)} bar, min {MIN_BARS})")

    close = frame["Close"].astype(float)
    high = frame["High"].astype(float)
    low = frame["Low"].astype(float)
    open_ = frame["Open"].astype(float)
    volume = frame["Volume"].astype(float).fillna(0.0)

    ma10 = sma(close, 10)
    ma20 = sma(close, 20)
    rsi = rsi_wilder(close, 14)
    sar = parabolic_sar(high, low, close)
    vol_ma20 = sma(volume, 20)

    last = frame.index[-1]
    prev_close = _safe_float(close.iloc[-2])
    last_close = _safe_float(close.iloc[-1])
    last_open = _safe_float(open_.iloc[-1])
    last_high = _safe_float(high.iloc[-1])
    last_low = _safe_float(low.iloc[-1])
    last_volume = _safe_float(volume.iloc[-1])
    last_ma10 = _safe_float(ma10.iloc[-1])
    last_ma20 = _safe_float(ma20.iloc[-1])
    prev_ma10 = _safe_float(ma10.iloc[-2])
    prev_ma20 = _safe_float(ma20.iloc[-2])
    last_rsi = _safe_float(rsi.iloc[-1])
    prev_rsi = _safe_float(rsi.iloc[-2])
    last_sar = _safe_float(sar.iloc[-1])
    last_vol_ma = _safe_float(vol_ma20.iloc[-1])

    needed = [
        last_close,
        last_open,
        last_high,
        last_low,
        last_ma10,
        last_ma20,
        prev_ma10,
        prev_ma20,
        last_rsi,
        last_sar,
        last_vol_ma,
        last_volume,
    ]
    if any(v is None for v in needed):
        raise ValueError(f"{ticker}: indikator belum lengkap pada bar terakhir")

    pct_change = 0.0
    if prev_close and prev_close != 0:
        pct_change = (last_close - prev_close) / prev_close * 100.0

    vol_ratio = (last_volume / last_vol_ma) if last_vol_ma else 0.0
    sar_bullish_series = sar < close
    sar_bullish = bool(last_sar < last_close)

    sar_just_flipped = False
    lookback = min(3, len(sar_bullish_series) - 1)
    for offset in range(lookback):
        idx = -1 - offset
        prev_idx = idx - 1
        if bool(sar_bullish_series.iloc[idx]) and not bool(sar_bullish_series.iloc[prev_idx]):
            sar_just_flipped = True
            break

    window = frame.iloc[-20:]
    high_20d = float(window["High"].max())
    low_20d = float(window["Low"].min())

    date_value = last
    if hasattr(date_value, "strftime"):
        date_str = date_value.strftime("%Y-%m-%d")
    else:
        date_str = str(date_value)[:10]

    ma_status = classify_ma_status(
        last_close, last_ma10, last_ma20, prev_ma10, prev_ma20
    )

    tx_value_idr = float(last_close) * float(last_volume)
    tx_value_bn = round(tx_value_idr / 1_000_000_000, 2)

    return {
        "ticker": ticker,
        "category": category or "MIDCAP_AGGRESSIVE",
        "date": date_str,
        "open": last_open,
        "high": last_high,
        "low": last_low,
        "close": last_close,
        "pct_change": pct_change,
        "ma10": last_ma10,
        "ma20": last_ma20,
        "ma10_prev": prev_ma10,
        "ma20_prev": prev_ma20,
        "ma_status": ma_status,
        "sar_bullish": sar_bullish,
        "sar_value": last_sar,
        "sar_just_flipped": sar_just_flipped,
        "rsi14": last_rsi,
        "rsi_prev": prev_rsi if prev_rsi is not None else last_rsi,
        "volume": last_volume,
        "vol_ma20": last_vol_ma,
        "vol_ratio": vol_ratio,
        "tx_value_idr": tx_value_idr,
        "tx_value_bn": tx_value_bn,
        "high_20d": high_20d,
        "low_20d": low_20d,
        "upper_shadow_ratio": upper_shadow_ratio(
            last_open, last_high, last_low, last_close
        ),
    }
