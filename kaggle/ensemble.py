"""Ensemble combiner for XGBoost + ElasticNet + LSTM predictors.

Strategy: weighted average of position signals.
Weights learned by minimising negative Sharpe on a held-out blend set.
Fallback: equal weights if optimisation fails.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from kaggle.predictor import ReturnPredictor
from kaggle.elastic_net_predictor import ElasticNetPredictor
from kaggle.lstm_predictor import LSTMPredictor
from kaggle.backtest_bridge import compute_modified_sharpe

TRADING_DAYS = 252
VOL_TARGET = 0.15
MAX_POSITION = 1.5


class EnsemblePredictor:
    """Blend XGBoost + ElasticNet + LSTM positions.

    Fitting:
      1. Fit all sub-models on fit_df.
      2. On blend_df, generate positions from each.
      3. Grid-search weights to maximise modified Sharpe on blend_df.

    Prediction:
      Weighted average of positions from all sub-models.
    """

    def __init__(
        self,
        vol_target: float = VOL_TARGET,
        seed: int = 42,
        use_xgb: bool = True,
        use_enet: bool = True,
        use_lstm: bool = True,
    ):
        self.vol_target = vol_target
        self.seed = seed
        self.use_xgb = use_xgb
        self.use_enet = use_enet
        self.use_lstm = use_lstm

        self.feature_cols_: list[str] = []
        self.weights_: dict[str, float] = {}
        self._models: dict[str, ReturnPredictor | ElasticNetPredictor | LSTMPredictor] = {}

    def _build_models(self) -> dict:
        models = {}
        if self.use_xgb:
            models["xgb"] = ReturnPredictor(vol_target=self.vol_target, seed=self.seed)
        if self.use_enet:
            try:
                models["enet"] = ElasticNetPredictor(vol_target=self.vol_target, seed=self.seed)
            except ImportError:
                print("  ElasticNet unavailable — skipping")
        if self.use_lstm:
            models["lstm"] = LSTMPredictor(vol_target=self.vol_target, seed=self.seed)
        return models

    def fit(
        self,
        fit_df: pd.DataFrame,
        feature_cols: list[str],
        blend_df: pd.DataFrame | None = None,
    ) -> "EnsemblePredictor":
        """Fit all sub-models, then optimise blend weights on blend_df."""
        self.feature_cols_ = feature_cols
        self._models = self._build_models()

        print(f"  Fitting {len(self._models)} sub-models on {len(fit_df)} rows...")
        for name, model in self._models.items():
            print(f"    → {name}")
            val = blend_df if name != "enet" else None  # ElasticNet uses internal CV
            model.fit(fit_df, feature_cols, val_df=val)

        # Optimise weights on blend set
        if blend_df is not None and len(blend_df) > 20 and "y" in blend_df.columns:
            self.weights_ = self._optimise_weights(blend_df)
        else:
            n = len(self._models)
            self.weights_ = {k: 1.0 / n for k in self._models}

        print(f"  Ensemble weights: {self.weights_}")
        return self

    def _optimise_weights(self, blend_df: pd.DataFrame) -> dict[str, float]:
        """Grid search over weight combinations, pick best modified Sharpe."""
        positions = {
            name: model.predict_position(blend_df)
            for name, model in self._models.items()
        }
        returns = blend_df["y"]
        names = list(positions.keys())

        if len(names) == 1:
            return {names[0]: 1.0}

        # Grid: 5 evenly spaced weights per model summing to 1
        best_sharpe = -np.inf
        best_w = {k: 1.0 / len(names) for k in names}

        steps = np.linspace(0, 1, 6)  # 0, 0.2, 0.4, 0.6, 0.8, 1.0

        if len(names) == 2:
            for w0 in steps:
                w1 = 1.0 - w0
                combo = positions[names[0]] * w0 + positions[names[1]] * w1
                stats = compute_modified_sharpe(combo, returns, self.vol_target)
                if stats["sharpe_ratio"] > best_sharpe:
                    best_sharpe = stats["sharpe_ratio"]
                    best_w = {names[0]: w0, names[1]: w1}

        elif len(names) == 3:
            for w0 in steps:
                for w1 in steps:
                    w2 = 1.0 - w0 - w1
                    if w2 < 0:
                        continue
                    combo = (
                        positions[names[0]] * w0 +
                        positions[names[1]] * w1 +
                        positions[names[2]] * w2
                    )
                    stats = compute_modified_sharpe(combo, returns, self.vol_target)
                    if stats["sharpe_ratio"] > best_sharpe:
                        best_sharpe = stats["sharpe_ratio"]
                        best_w = {names[0]: w0, names[1]: w1, names[2]: w2}

        return best_w

    def predict_position(
        self,
        df: pd.DataFrame,
        realised_vol: pd.Series | None = None,
    ) -> pd.Series:
        if not self._models:
            raise RuntimeError("Call fit() first")

        combo = pd.Series(0.0, index=df.index)
        total_w = sum(self.weights_.values())

        for name, model in self._models.items():
            w = self.weights_.get(name, 0.0)
            if w > 0:
                pos = model.predict_position(df, realised_vol=realised_vol)
                combo += pos * (w / total_w)

        return combo.clip(-MAX_POSITION, MAX_POSITION)

    # Expose predict_raw for backtest_bridge compatibility
    def predict_raw(self, df: pd.DataFrame) -> np.ndarray:
        return self.predict_position(df).values
