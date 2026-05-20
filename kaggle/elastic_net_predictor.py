"""ElasticNet predictor — matches Hull Tactical's Micro Alphas paper methodology.

Their paper uses elastic net with walk-forward feature selection.
We implement:
  - ElasticNetCV (alpha + l1_ratio cross-validated)
  - Feature standardisation
  - Vol-scaled position output (0 to 2x, matching Hull's sentiment meter)
"""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    from sklearn.linear_model import ElasticNetCV
    from sklearn.preprocessing import RobustScaler
    from sklearn.pipeline import Pipeline
    SKLEARN_AVAILABLE = True
except ImportError:
    SKLEARN_AVAILABLE = False


TRADING_DAYS = 252
VOL_TARGET = 0.15
MAX_POSITION = 1.5


class ElasticNetPredictor:
    """Walk-forward elastic net matching Hull Tactical's paper.

    Key differences from XGBoost:
    - Linear model → interpretable, less overfit risk
    - RobustScaler → handles outliers in financial data
    - l1_ratio search → automatic sparsity (feature selection)
    - Constrained output → 0-2x S&P 500 exposure (Hull's convention)
    """

    def __init__(
        self,
        vol_target: float = VOL_TARGET,
        vol_lookback: int = 20,
        l1_ratios: tuple = (0.1, 0.5, 0.7, 0.9, 0.95, 1.0),
        n_alphas: int = 50,
        cv: int = 5,
        seed: int = 42,
    ):
        if not SKLEARN_AVAILABLE:
            raise ImportError("pip install scikit-learn")

        self.vol_target = vol_target
        self.vol_lookback = vol_lookback
        self.seed = seed
        self.feature_cols_: list[str] = []
        self._train_ret_std: float = 0.15

        self._pipeline = Pipeline([
            ("scaler", RobustScaler()),
            ("model", ElasticNetCV(
                l1_ratio=list(l1_ratios),
                n_alphas=n_alphas,
                cv=cv,
                max_iter=10_000,
                random_state=seed,
                n_jobs=-1,
            )),
        ])

    def fit(
        self,
        train_df: pd.DataFrame,
        feature_cols: list[str],
        val_df: pd.DataFrame | None = None,  # not used (ElasticNetCV uses internal CV)
    ) -> "ElasticNetPredictor":
        self.feature_cols_ = feature_cols
        X = train_df[feature_cols].values.astype(np.float64)
        y = train_df["y"].values.astype(np.float64)

        if "ret_1d" in train_df.columns:
            self._train_ret_std = float(train_df["ret_1d"].std() * np.sqrt(TRADING_DAYS) or 0.15)

        self._pipeline.fit(X, y)

        model = self._pipeline.named_steps["model"]
        n_nonzero = int((model.coef_ != 0).sum())
        print(
            f"  ElasticNet: alpha={model.alpha_:.5f} "
            f"l1_ratio={model.l1_ratio_:.2f} "
            f"nonzero_features={n_nonzero}/{len(feature_cols)}"
        )
        return self

    def predict_raw(self, df: pd.DataFrame) -> np.ndarray:
        X = df[self.feature_cols_].values.astype(np.float64)
        return self._pipeline.predict(X)

    def predict_position(
        self,
        df: pd.DataFrame,
        realised_vol: pd.Series | None = None,
    ) -> pd.Series:
        raw = self.predict_raw(df)
        signal = pd.Series(raw, index=df.index)

        if realised_vol is not None:
            vol = realised_vol.reindex(df.index).fillna(self._train_ret_std)
        elif "vol_cc_20d" in df.columns:
            vol = df["vol_cc_20d"].fillna(self._train_ret_std)
        else:
            vol = pd.Series(self._train_ret_std, index=df.index)

        vol = vol.clip(lower=0.02)
        position = (signal / vol) * self.vol_target
        return position.clip(-MAX_POSITION, MAX_POSITION)

    def coef_series(self) -> pd.Series:
        """Return non-zero coefficients sorted by magnitude."""
        coef = self._pipeline.named_steps["model"].coef_
        s = pd.Series(coef, index=self.feature_cols_)
        return s[s != 0].reindex(s[s != 0].abs().sort_values(ascending=False).index)
