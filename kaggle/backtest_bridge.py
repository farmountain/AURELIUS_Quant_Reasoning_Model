"""Bridge between Kaggle predictions and AURELIUS walk-forward + CRV gate."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

# Add project root to path so aureus imports work
sys.path.insert(0, str(Path(__file__).parent.parent / "python"))

from aureus.walk_forward import WalkForwardValidator, WalkForwardAnalysis
from kaggle.feature_engineer import FeatureEngineer, TRADING_DAYS
from kaggle.predictor import ReturnPredictor


def compute_modified_sharpe(
    positions: pd.Series,
    daily_returns: pd.Series,
    vol_target: float = 0.15,
) -> dict[str, float]:
    """Compute modified Sharpe matching competition metric.

    strategy_return[t] = position[t-1] * market_return[t]
    modified_sharpe = mean / std * sqrt(252), penalised if vol > vol_target.

    Returns dict with sharpe_ratio, annualised_return, annualised_vol, max_drawdown.
    """
    strat_ret = positions.shift(1) * daily_returns
    strat_ret = strat_ret.dropna()

    ann_ret = strat_ret.mean() * TRADING_DAYS
    ann_vol = strat_ret.std() * np.sqrt(TRADING_DAYS)
    sharpe = ann_ret / ann_vol if ann_vol > 0 else 0.0

    # Penalise if vol exceeds target (modified Sharpe)
    if ann_vol > vol_target:
        sharpe = sharpe * (vol_target / ann_vol)

    # Drawdown
    cum = (1 + strat_ret).cumprod()
    roll_max = cum.cummax()
    drawdown = (cum - roll_max) / roll_max
    max_dd = float(drawdown.min())

    return {
        "sharpe_ratio": float(sharpe),
        "annualised_return": float(ann_ret),
        "annualised_vol": float(ann_vol),
        "max_drawdown": float(max_dd),
    }


class KaggleBacktestBridge:
    """Run walk-forward validation on Kaggle data using AURELIUS WalkForwardValidator."""

    def __init__(
        self,
        num_windows: int = 5,
        train_ratio: float = 0.7,
        min_test_sharpe: float = 0.3,
        max_degradation: float = 0.5,
        vol_target: float = 0.15,
    ):
        self.wfv = WalkForwardValidator(
            train_ratio=train_ratio,
            test_ratio=1 - train_ratio,
            num_windows=num_windows,
            max_degradation=max_degradation,
            min_test_sharpe=min_test_sharpe,
        )
        self.vol_target = vol_target
        self.oos_positions_: pd.Series | None = None   # stacked OOS positions
        self.oos_returns_: pd.Series | None = None

    def run(
        self,
        train_parquet: str,
        fe: FeatureEngineer,
        predictor: ReturnPredictor,
    ) -> WalkForwardAnalysis:
        """Full walk-forward loop.

        For each window:
          1. Split data
          2. Build features
          3. Fit predictor on train features
          4. Predict positions on test features
          5. Compute modified Sharpe on test returns
        """
        from aureus.walk_forward import WalkForwardWindow, WalkForwardResult
        import tempfile, os

        df_full = pd.read_parquet(train_parquet)
        df_full = df_full.sort_values("timestamp").reset_index(drop=True)

        windows = self.wfv.create_windows(train_parquet)
        results = []
        all_positions = []
        all_returns = []

        with tempfile.TemporaryDirectory() as tmpdir:
            for window in windows:
                train_mask = (
                    (df_full["timestamp"] >= window.train_start) &
                    (df_full["timestamp"] <= window.train_end)
                )
                test_mask = (
                    (df_full["timestamp"] >= window.test_start) &
                    (df_full["timestamp"] <= window.test_end)
                )
                df_train = df_full[train_mask].copy()
                df_test = df_full[test_mask].copy()

                if len(df_train) < 60 or len(df_test) < 10:
                    print(f"  Window {window.window_id}: insufficient data, skipping")
                    continue

                # Feature engineering
                fe_new = FeatureEngineer()
                train_feat = fe_new.fit_transform(df_train)
                test_feat = fe_new.transform(df_test)

                if train_feat.empty or test_feat.empty:
                    print(f"  Window {window.window_id}: empty features, skipping")
                    continue

                feature_cols = fe_new.X_cols

                # Split train into fit/val (last 20% of train as val)
                n_val = max(1, int(len(train_feat) * 0.2))
                fit_df = train_feat.iloc[:-n_val]
                val_df = train_feat.iloc[-n_val:]

                # Fit
                pred = ReturnPredictor(vol_target=self.vol_target)
                pred.fit(fit_df, feature_cols, val_df=val_df)

                # Predict positions on train + test
                train_positions = pred.predict_position(train_feat)
                test_positions = pred.predict_position(test_feat)

                # Compute Sharpe
                train_ret = train_feat["y"] if "y" in train_feat else pd.Series(dtype=float)
                test_ret = test_feat.get("y", pd.Series(dtype=float))

                train_stats = compute_modified_sharpe(train_positions, train_ret, self.vol_target)
                test_stats = compute_modified_sharpe(test_positions, test_ret, self.vol_target)

                result = self.wfv.analyze_window_results(window, train_stats, test_stats)
                results.append(result)

                all_positions.append(test_positions)
                all_returns.append(test_ret)

                print(
                    f"  Window {window.window_id}: "
                    f"train_sharpe={train_stats['sharpe_ratio']:.3f} "
                    f"test_sharpe={test_stats['sharpe_ratio']:.3f} "
                    f"overfit={result.is_overfitting}"
                )

        if all_positions:
            self.oos_positions_ = pd.concat(all_positions, ignore_index=True)
            self.oos_returns_ = pd.concat(all_returns, ignore_index=True)

        analysis = self.wfv.validate(windows[:len(results)], results)
        print(f"\nWalk-forward: passed={analysis.passed}  avg_test_sharpe={analysis.avg_test_sharpe:.3f}")
        if analysis.failure_reasons:
            for r in analysis.failure_reasons:
                print(f"  FAIL: {r}")
        return analysis
