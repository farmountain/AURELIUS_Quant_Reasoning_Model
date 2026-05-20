"""XGBoost excess-return predictor with vol-scaled position output."""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    import xgboost as xgb
    XGB_AVAILABLE = True
except ImportError:
    XGB_AVAILABLE = False

try:
    from sklearn.linear_model import Ridge
    from sklearn.preprocessing import StandardScaler
    SKLEARN_AVAILABLE = True
except ImportError:
    SKLEARN_AVAILABLE = False


VOL_TARGET = 0.15          # annualised target volatility (15%)
TRADING_DAYS = 252
MAX_POSITION = 1.5         # cap abs leverage


class ReturnPredictor:
    """Predict next-day excess return signal, output vol-scaled position.

    Uses XGBoost if available, falls back to Ridge regression.
    """

    def __init__(
        self,
        vol_target: float = VOL_TARGET,
        vol_lookback: int = 20,
        n_estimators: int = 400,
        max_depth: int = 4,
        learning_rate: float = 0.05,
        subsample: float = 0.8,
        colsample_bytree: float = 0.8,
        seed: int = 42,
    ):
        self.vol_target = vol_target
        self.vol_lookback = vol_lookback
        self.seed = seed

        if XGB_AVAILABLE:
            self._model = xgb.XGBRegressor(
                n_estimators=n_estimators,
                max_depth=max_depth,
                learning_rate=learning_rate,
                subsample=subsample,
                colsample_bytree=colsample_bytree,
                random_state=seed,
                n_jobs=-1,
                objective="reg:squarederror",
                early_stopping_rounds=30,
            )
            self._backend = "xgboost"
        elif SKLEARN_AVAILABLE:
            self._scaler = StandardScaler()
            self._model = Ridge(alpha=1.0)
            self._backend = "ridge"
        else:
            raise ImportError("Install xgboost or scikit-learn: pip install xgboost scikit-learn")

        self.feature_cols_: list[str] = []
        self._train_ret_std: float = 0.01  # fallback vol estimate

    def fit(
        self,
        train_df: pd.DataFrame,
        feature_cols: list[str],
        val_df: pd.DataFrame | None = None,
    ) -> "ReturnPredictor":
        """Fit model on training features.

        Args:
            train_df: DataFrame with feature_cols + 'y' column.
            feature_cols: Feature column names.
            val_df: Optional validation set for XGBoost early stopping.
        """
        self.feature_cols_ = feature_cols
        X = train_df[feature_cols].values.astype(np.float32)
        y = train_df["y"].values.astype(np.float32)

        # Store realised vol for position scaling
        if "ret_1d" in train_df.columns:
            self._train_ret_std = float(
                train_df["ret_1d"].std() * np.sqrt(TRADING_DAYS) or 0.15
            )
        else:
            self._train_ret_std = 0.15

        if self._backend == "xgboost":
            eval_set = None
            if val_df is not None:
                X_val = val_df[feature_cols].values.astype(np.float32)
                y_val = val_df["y"].values.astype(np.float32)
                eval_set = [(X_val, y_val)]
            self._model.fit(
                X, y,
                eval_set=eval_set,
                verbose=False,
            )
        else:
            X_scaled = self._scaler.fit_transform(X)
            self._model.fit(X_scaled, y)

        return self

    def predict_raw(self, df: pd.DataFrame) -> np.ndarray:
        """Raw model output (excess return forecast, unconstrained)."""
        X = df[self.feature_cols_].values.astype(np.float32)
        if self._backend == "xgboost":
            return self._model.predict(X)
        else:
            return self._model.predict(self._scaler.transform(X))

    def predict_position(
        self,
        df: pd.DataFrame,
        realised_vol: pd.Series | None = None,
    ) -> pd.Series:
        """Vol-scaled position in [-MAX_POSITION, MAX_POSITION].

        Position = (signal / realised_vol) * vol_target
        Positive → long S&P 500, negative → short.

        Args:
            df: Feature dataframe.
            realised_vol: Annualised realised vol series aligned to df index.
                          If None, uses vol_20d column or train fallback.
        """
        raw = self.predict_raw(df)
        signal = pd.Series(raw, index=df.index)

        if realised_vol is not None:
            vol = realised_vol.reindex(df.index).fillna(self._train_ret_std)
        elif "vol_20d" in df.columns:
            vol = df["vol_20d"].fillna(self._train_ret_std)
        else:
            vol = pd.Series(self._train_ret_std, index=df.index)

        vol = vol.clip(lower=0.02)  # floor at 2% to avoid extreme leverage

        position = (signal / vol) * self.vol_target
        position = position.clip(-MAX_POSITION, MAX_POSITION)
        return position

    def feature_importance(self) -> pd.Series | None:
        """Feature importances (XGBoost only)."""
        if self._backend != "xgboost":
            return None
        imp = self._model.feature_importances_
        return pd.Series(imp, index=self.feature_cols_).sort_values(ascending=False)
