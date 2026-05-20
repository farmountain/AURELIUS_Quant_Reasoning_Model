"""Feature engineering: OHLCV + Hull signals → ML features + target.

Covers all signal categories from Hull Tactical's Micro Alphas paper:
  - Technical / momentum (State Dependent Momentum)
  - Volatility regime (VIX-style from OHLCV)
  - Seasonal anomalies (Sell in May, Turn of Month, FOMC pre-announcement)
  - Put-call proxy (vol spread)
  - Correlation / cross-asset
  - Fundamental (earnings yield proxy via PE-inverse)
  - Hull proprietary signals (hull_signal_* columns passed through)
"""

from __future__ import annotations

import numpy as np
import pandas as pd


TRADING_DAYS = 252
RF_ANNUAL = 0.05
_RF_DAILY = RF_ANNUAL / TRADING_DAYS

# FOMC approximate meeting months (1-indexed)
_FOMC_MONTHS = {1, 3, 5, 6, 7, 9, 11, 12}


def _safe_rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def _macd_signal(series: pd.Series) -> pd.Series:
    ema12 = series.ewm(span=12, min_periods=12).mean()
    ema26 = series.ewm(span=26, min_periods=26).mean()
    macd = ema12 - ema26
    signal = macd.ewm(span=9, min_periods=9).mean()
    return macd - signal  # histogram


def _realised_vol(log_ret: pd.Series, window: int) -> pd.Series:
    return log_ret.rolling(window).std() * np.sqrt(TRADING_DAYS)


def _parkinson_vol(high: pd.Series, low: pd.Series, window: int = 20) -> pd.Series:
    """Parkinson high-low range vol estimator (more efficient than close-to-close)."""
    hl = np.log(high / low) ** 2
    return np.sqrt(hl.rolling(window).mean() / (4 * np.log(2))) * np.sqrt(TRADING_DAYS)


def _yang_zhang_vol(
    open_: pd.Series,
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    window: int = 20,
) -> pd.Series:
    """Yang-Zhang open-high-low-close vol estimator."""
    log_oc = np.log(open_ / close.shift(1))
    log_co = np.log(close / open_)
    log_ho = np.log(high / open_)
    log_lo = np.log(low / open_)
    rs = log_ho * (log_ho - log_co) + log_lo * (log_lo - log_co)
    k = 0.34 / (1.34 + (window + 1) / (window - 1))
    yz = log_oc.rolling(window).var() + k * log_co.rolling(window).var() + (1 - k) * rs.rolling(window).mean()
    return np.sqrt(yz * TRADING_DAYS)


def _state_dependent_momentum(
    log_ret: pd.Series,
    short_window: int = 21,
    long_window: int = 126,
    vol_window: int = 21,
) -> pd.Series:
    """Hull Tactical's State Dependent Momentum.

    Scales trend signal by inverse vol regime:
      signal = (short_mom / long_mom) / vol
    Positive in low-vol uptrend; negative in high-vol downtrend.
    """
    short_mom = log_ret.rolling(short_window).sum()
    long_mom = log_ret.rolling(long_window).sum()
    vol = _realised_vol(log_ret, vol_window).clip(lower=0.02)
    return (short_mom - long_mom * short_window / long_window) / vol


def _vol_term_structure(
    log_ret: pd.Series,
    short_w: int = 5,
    long_w: int = 60,
) -> pd.Series:
    """Vol term structure: short/long vol ratio — proxy for VIX term structure."""
    short_vol = _realised_vol(log_ret, short_w).clip(lower=0.01)
    long_vol = _realised_vol(log_ret, long_w).clip(lower=0.01)
    return short_vol / long_vol


def _put_call_proxy(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 10) -> pd.Series:
    """Put-call sentiment proxy from price action.

    Uses downside/upside vol asymmetry as proxy for hedging demand (put-call ratio).
    Negative (downside vol > upside) → fear → high put demand.
    """
    up_move = (high - close.shift(1)).clip(lower=0)
    dn_move = (close.shift(1) - low).clip(lower=0)
    up_vol = up_move.rolling(window).mean()
    dn_vol = dn_move.rolling(window).mean()
    return dn_vol / up_vol.replace(0, np.nan) - 1  # > 0 bearish, < 0 bullish


def _fomc_pre_announcement_dummy(dates: pd.Series) -> pd.Series:
    """Binary 1 for days within 2 trading days before estimated FOMC meeting.

    FOMC meetings typically on Tuesday/Wednesday of specific weeks in FOMC months.
    Simplified: flag last 2 days of each FOMC month as pre-announcement.
    """
    dummy = pd.Series(0, index=dates.index)
    if hasattr(dates.iloc[0], "month"):
        dt = dates
    else:
        try:
            dt = pd.to_datetime(dates, unit="ms")
        except Exception:
            return dummy

    is_fomc_month = dt.dt.month.isin(_FOMC_MONTHS)
    # Flag the last 3 calendar days of each fomc month as pre-announcement window
    is_month_end = dt.dt.is_month_end | (dt.dt.day >= 28)
    dummy[is_fomc_month & is_month_end] = 1
    return dummy


def _turn_of_month(dates: pd.Series, window: int = 3) -> pd.Series:
    """Turn-of-month dummy: 1 for first/last `window` trading days of month."""
    dummy = pd.Series(0, index=dates.index)
    try:
        dt = pd.to_datetime(dates if hasattr(dates.iloc[0], "month") else dates, unit="ms" if not hasattr(dates.iloc[0], "month") else None)
    except Exception:
        return dummy
    day = dt.dt.day
    month_end = dt.dt.days_in_month
    dummy[(day <= window) | (day >= month_end - window + 1)] = 1
    return dummy


def _sell_in_may(dates: pd.Series) -> pd.Series:
    """Sell-in-May / Halloween effect: 1 for May–Oct, 0 for Nov–Apr."""
    dummy = pd.Series(0, index=dates.index)
    try:
        dt = pd.to_datetime(dates if hasattr(dates.iloc[0], "month") else dates, unit="ms" if not hasattr(dates.iloc[0], "month") else None)
    except Exception:
        return dummy
    dummy[dt.dt.month.isin([5, 6, 7, 8, 9, 10])] = 1
    return dummy


def _correlation_regime(log_ret: pd.Series, window: int = 20) -> pd.Series:
    """Autocorrelation of returns (Hull's correlation screening).

    High positive autocorr → trending. High negative → mean-reverting.
    """
    return log_ret.rolling(window).apply(
        lambda x: x.autocorr(lag=1) if len(x) > 2 else 0.0, raw=False
    )


class FeatureEngineer:
    """Build Hull-Tactical-aligned ML features + excess-return target.

    Feature groups (all lag-safe, shifted 1 period to prevent look-ahead):
      A. Price momentum (1d, 5d, 10d, 20d, 63d, 126d, 252d log returns)
      B. Realised vol (5d, 20d, 60d close-to-close; Parkinson 20d; Yang-Zhang 20d)
      C. Vol regime (term structure short/long ratio)
      D. RSI (7, 14, 21-day)
      E. MACD histogram
      F. State Dependent Momentum (Hull's own signal)
      G. Put-call proxy (downside/upside vol asymmetry)
      H. Seasonality (Sell in May, Turn of Month, FOMC pre-announcement)
      I. Autocorrelation regime (correlation screening)
      J. MA ratios (close / 20d, 50d, 200d MA)
      K. Hull proprietary signals (hull_signal_* columns, shifted 1)
    """

    def __init__(self, drop_hull_signals: bool = False):
        self.drop_hull_signals = drop_hull_signals
        self.feature_cols_: list[str] = []
        self._date_col: str | None = None

    def _get_dates(self, df: pd.DataFrame) -> pd.Series:
        """Return a Series of datetime values for seasonal features."""
        ts = df["timestamp"]
        try:
            return pd.to_datetime(ts, unit="ms")
        except Exception:
            return ts

    def _build(self, df: pd.DataFrame) -> pd.DataFrame:
        c = df["close"]
        h = df["high"]
        lo = df["low"]
        o = df["open"]
        log_ret = np.log(c / c.shift(1))

        out = pd.DataFrame(index=df.index)
        out["timestamp"] = df["timestamp"]
        out["symbol"] = df["symbol"]

        # A. Momentum
        for w in (1, 5, 10, 20, 63, 126, 252):
            out[f"ret_{w}d"] = log_ret.rolling(w).sum().shift(1)

        # B. Volatility
        for w in (5, 20, 60):
            out[f"vol_cc_{w}d"] = _realised_vol(log_ret, w).shift(1)
        out["vol_park_20d"] = _parkinson_vol(h, lo, 20).shift(1)
        out["vol_yz_20d"] = _yang_zhang_vol(o, h, lo, c, 20).shift(1)

        # C. Vol regime / term structure
        out["vol_ts_ratio"] = _vol_term_structure(log_ret).shift(1)

        # D. RSI
        for p in (7, 14, 21):
            out[f"rsi_{p}"] = _safe_rsi(c, p).shift(1)

        # E. MACD histogram
        out["macd_hist"] = _macd_signal(c).shift(1)

        # F. State Dependent Momentum (Hull's core signal)
        out["state_dep_mom"] = _state_dependent_momentum(log_ret).shift(1)

        # G. Put-call proxy
        out["put_call_proxy"] = _put_call_proxy(h, lo, c).shift(1)

        # H. Seasonality
        dates = self._get_dates(df)
        out["sell_in_may"] = _sell_in_may(dates).values
        out["turn_of_month"] = _turn_of_month(dates).values
        out["fomc_pre"] = _fomc_pre_announcement_dummy(dates).values

        # I. Autocorrelation regime
        out["autocorr_20d"] = _correlation_regime(log_ret, 20).shift(1)

        # J. MA ratios
        for w in (20, 50, 200):
            out[f"ma_ratio_{w}d"] = (c / c.rolling(w).mean()).shift(1)

        # K. Hull proprietary signals (pass through, shift 1)
        if not self.drop_hull_signals:
            for col in [c for c in df.columns if c.startswith("hull_signal_")]:
                out[col] = df[col].shift(1)

        # Target: next-day excess log return
        out["y"] = log_ret - _RF_DAILY

        # Row id
        if "row_id" in df.columns:
            out["row_id"] = df["row_id"]

        return out

    def fit_transform(self, df: pd.DataFrame) -> pd.DataFrame:
        """Build features for training (includes valid target y)."""
        result = self._build(df)
        non_meta = [c for c in result.columns if c not in ("timestamp", "symbol", "y", "row_id")]
        result = result.dropna(subset=non_meta)
        result = result.iloc[:-1]  # last row has look-ahead y
        self.feature_cols_ = non_meta
        return result.reset_index(drop=True)

    def transform(self, df: pd.DataFrame) -> pd.DataFrame:
        """Build features for inference (y unreliable — ignore)."""
        result = self._build(df)
        non_y = [c for c in result.columns if c != "y"]
        result = result[non_y].dropna(
            subset=[c for c in self.feature_cols_ if c in result.columns]
        )
        if not self.feature_cols_:
            self.feature_cols_ = [
                c for c in result.columns
                if c not in ("timestamp", "symbol", "row_id")
            ]
        return result.reset_index(drop=True)

    @property
    def X_cols(self) -> list[str]:
        return self.feature_cols_
