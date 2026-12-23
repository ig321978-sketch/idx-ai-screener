"""Hand-written short-term momentum indicators (pandas/numpy only).

EMA 5 / EMA 10 / EMA 20, SMA 20, Parabolic SAR (step 0.02, max 0.20), Wilder RSI 14,
Wilder ATR 14, and Volume MA 10 / 20. pandas-ta is not used.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

MIN_BARS = 30
BREAKOUT_BARS = 10
PULLBACK_TOLERANCE = 0.01

MA_EMA_GOLDEN_CROSS = "EMA_GOLDEN_CROSS"
MA_MOMENTUM_ALIGNED = "MOMENTUM_ALIGNED"
MA_BREAKOUT_MA = "BREAKOUT_MA"
MA_BEARISH = "BEARISH"
MA_CONSOLIDATION = "CONSOLIDATION"


def sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(window=period, min_periods=period).mean()


def ema(series: pd.Series, period: int) -> pd.Series:
    """Exponential moving average, TradingView-style span, no adjust."""
    return series.astype(float).ewm(span=period, adjust=False, min_periods=period).mean()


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


def atr_wilder(
    high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14
) -> pd.Series:
    """Wilder ATR.

    True range uses the previous close. The first ATR is the SMA of the first
    `period` true ranges. Subsequent values use Wilder smoothing.
    """
    highs = high.astype(float).to_numpy()
    lows = low.astype(float).to_numpy()
    closes = close.astype(float).to_numpy()
    n = len(closes)
    atr = np.full(n, np.nan)
    if n <= period:
        return pd.Series(atr, index=close.index)

    tr = np.empty(n, dtype=float)
    tr[0] = highs[0] - lows[0]
    for i in range(1, n):
        tr[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )

    atr[period - 1] = float(np.mean(tr[:period]))
    for i in range(period, n):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return pd.Series(atr, index=close.index)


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
    ema5: float,
    ema20: float,
    ema5_prev: float,
    ema20_prev: float,
) -> str:
    """Classify the EMA5 / EMA20 structure.

    EMA_GOLDEN_CROSS: EMA5 crossed above EMA20 on this bar.
    MOMENTUM_ALIGNED: close > ema5 > ema20.
    BREAKOUT_MA: close above both EMAs, EMA5 still below EMA20 but rising.
    BEARISH: close < ema20 or ema5 < ema20.
    CONSOLIDATION: the rest, mainly a pullback between EMA20 and EMA5 in an
        uptrend.
    """
    if close > ema20 and ema5_prev <= ema20_prev and ema5 > ema20:
        return MA_EMA_GOLDEN_CROSS
    if close > ema5 > ema20:
        return MA_MOMENTUM_ALIGNED
    if close > ema5 and close > ema20 and ema5 < ema20 and ema5 > ema5_prev:
        return MA_BREAKOUT_MA
    if close < ema20 or ema5 < ema20:
        return MA_BEARISH
    return MA_CONSOLIDATION


def upper_shadow_ratio(open_: float, high: float, low: float, close: float) -> float:
    span = high - low
    if span == 0:
        return 0.0
    return (high - max(open_, close)) / span


def close_strength_value(high: float, low: float, close: float) -> float:
    """Close location in the day's range: (close - low) / (high - low)."""
    span = high - low
    if span == 0:
        return 0.0
    return (close - low) / span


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
    """Return the latest short-term indicator snapshot for one ticker.

    high_5d / high_10d / low_5d use the last N completed bars including today.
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

    ema5 = ema(close, 5)
    ema10 = ema(close, 10)
    ema20 = ema(close, 20)
    ma20 = sma(close, 20)
    rsi = rsi_wilder(close, 14)
    atr = atr_wilder(high, low, close, 14)
    sar = parabolic_sar(high, low, close)
    vol_ma10 = sma(volume, 10)
    vol_ma20 = sma(volume, 20)

    last = frame.index[-1]
    prev_close = _safe_float(close.iloc[-2])
    last_close = _safe_float(close.iloc[-1])
    last_open = _safe_float(open_.iloc[-1])
    last_high = _safe_float(high.iloc[-1])
    last_low = _safe_float(low.iloc[-1])
    last_volume = _safe_float(volume.iloc[-1])
    last_ema5 = _safe_float(ema5.iloc[-1])
    last_ema10 = _safe_float(ema10.iloc[-1])
    prev_ema5 = _safe_float(ema5.iloc[-2])
    prev_ema10 = _safe_float(ema10.iloc[-2])
    last_ema20 = _safe_float(ema20.iloc[-1])
    prev_ema20 = _safe_float(ema20.iloc[-2])
    last_ma20 = _safe_float(ma20.iloc[-1])
    last_rsi = _safe_float(rsi.iloc[-1])
    prev_rsi = _safe_float(rsi.iloc[-2])
    last_atr = _safe_float(atr.iloc[-1])
    last_sar = _safe_float(sar.iloc[-1])
    last_vol_ma = _safe_float(vol_ma10.iloc[-1])
    last_vol_ma20 = _safe_float(vol_ma20.iloc[-1])

    needed = [
        last_close,
        last_open,
        last_high,
        last_low,
        last_ema5,
        last_ema10,
        prev_ema5,
        prev_ema10,
        last_ema20,
        prev_ema20,
        last_ma20,
        last_rsi,
        last_atr,
        last_sar,
        last_vol_ma,
        last_vol_ma20,
        last_volume,
    ]
    if any(v is None for v in needed):
        raise ValueError(f"{ticker}: indikator belum lengkap pada bar terakhir")

    pct_change = 0.0
    if prev_close and prev_close != 0:
        pct_change = (last_close - prev_close) / prev_close * 100.0

    vol_ratio_10 = (last_volume / last_vol_ma) if last_vol_ma else 0.0
    vol_ratio_20 = (last_volume / last_vol_ma20) if last_vol_ma20 else 0.0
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

    high_5d = float(frame.iloc[-5:]["High"].max())
    high_10d = float(frame.iloc[-10:]["High"].max())
    prior_high_10d = float(high.iloc[-BREAKOUT_BARS - 1 : -1].max())
    breakout_10d = last_close > prior_high_10d
    # Low menyentuh area EMA20, lalu ditutup di atasnya dengan candle hijau.
    ema20_bounce = (
        last_low <= last_ema20 * (1.0 + PULLBACK_TOLERANCE)
        and last_close > last_ema20
        and last_close > last_open
    )
    low_5d = float(frame.iloc[-5:]["Low"].min())

    date_value = last
    if hasattr(date_value, "strftime"):
        date_str = date_value.strftime("%Y-%m-%d")
    else:
        date_str = str(date_value)[:10]

    ma_status = classify_ma_status(
        last_close, last_ema5, last_ema20, prev_ema5, prev_ema20
    )
    strength = close_strength_value(last_high, last_low, last_close)
    dist_from_ema5_pct = (
        (last_close - last_ema5) / last_ema5 * 100.0 if last_ema5 else 0.0
    )
    atr_pct = (last_atr / last_close * 100.0) if last_close else 0.0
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
        "ema5": last_ema5,
        "ema10": last_ema10,
        "ema5_prev": prev_ema5,
        "ema10_prev": prev_ema10,
        "ema20": last_ema20,
        "ma20": last_ma20,
        "ma_status": ma_status,
        "dist_from_ema5_pct": dist_from_ema5_pct,
        "close_strength": strength,
        "close_strength_pct": strength * 100.0,
        "upper_shadow_ratio": upper_shadow_ratio(
            last_open, last_high, last_low, last_close
        ),
        "sar_bullish": sar_bullish,
        "sar_value": last_sar,
        "sar_just_flipped": sar_just_flipped,
        "rsi14": last_rsi,
        "rsi_prev": prev_rsi if prev_rsi is not None else last_rsi,
        "atr14": last_atr,
        "atr_pct": atr_pct,
        "volume": last_volume,
        "vol_ma10": last_vol_ma,
        "vol_ratio_10": vol_ratio_10,
        "vol_ma20": last_vol_ma20,
        "vol_ratio_20": vol_ratio_20,
        "tx_value_idr": tx_value_idr,
        "tx_value_bn": tx_value_bn,
        "high_5d": high_5d,
        "high_10d": high_10d,
        "low_5d": low_5d,
        "prior_high_10d": prior_high_10d,
        "breakout_10d": breakout_10d,
        "ema20_bounce": ema20_bounce,
    }
