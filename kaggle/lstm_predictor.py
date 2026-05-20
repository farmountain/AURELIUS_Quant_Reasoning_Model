"""LSTM predictor for temporal pattern capture.

Sequence model capturing time-dependencies XGBoost/ElasticNet miss:
  - Vol clustering (GARCH-like)
  - Momentum regime persistence
  - Multi-scale temporal patterns

Uses PyTorch if available, falls back gracefully.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

TRADING_DAYS = 252
VOL_TARGET = 0.15
MAX_POSITION = 1.5
SEQ_LEN = 20       # 20 trading days of history per prediction


class _LSTMNet:
    """Thin wrapper around PyTorch LSTM to avoid import-time crash."""

    def __init__(self, input_size: int, hidden: int, layers: int, dropout: float, seed: int):
        import torch
        import torch.nn as nn

        torch.manual_seed(seed)

        class _Net(nn.Module):
            def __init__(self):
                super().__init__()
                self.lstm = nn.LSTM(
                    input_size, hidden, num_layers=layers,
                    batch_first=True, dropout=dropout if layers > 1 else 0.0,
                )
                self.drop = nn.Dropout(dropout)
                self.head = nn.Linear(hidden, 1)

            def forward(self, x):
                out, _ = self.lstm(x)
                out = self.drop(out[:, -1, :])
                return self.head(out).squeeze(-1)

        self.net = _Net()
        self.torch = torch
        self.nn = nn

    def fit(self, X: np.ndarray, y: np.ndarray, epochs: int, lr: float, batch: int) -> None:
        import torch
        from torch.utils.data import TensorDataset, DataLoader

        X_t = torch.tensor(X, dtype=torch.float32)
        y_t = torch.tensor(y, dtype=torch.float32)
        ds = TensorDataset(X_t, y_t)
        dl = DataLoader(ds, batch_size=batch, shuffle=True)

        opt = torch.optim.Adam(self.net.parameters(), lr=lr)
        loss_fn = torch.nn.MSELoss()
        self.net.train()

        for ep in range(epochs):
            total = 0.0
            for xb, yb in dl:
                opt.zero_grad()
                pred = self.net(xb)
                loss = loss_fn(pred, yb)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(self.net.parameters(), 1.0)
                opt.step()
                total += loss.item()
            if (ep + 1) % 10 == 0:
                print(f"    LSTM epoch {ep+1}/{epochs}  loss={total/len(dl):.6f}")

    def predict(self, X: np.ndarray) -> np.ndarray:
        import torch
        self.net.eval()
        with torch.no_grad():
            out = self.net(torch.tensor(X, dtype=torch.float32))
        return out.numpy()


def _make_sequences(X: np.ndarray, y: np.ndarray | None, seq_len: int):
    """Convert flat feature matrix to (n_seq, seq_len, n_feat) format."""
    n = len(X)
    seqs_X, seqs_y = [], []
    for i in range(seq_len, n):
        seqs_X.append(X[i - seq_len:i])
        if y is not None:
            seqs_y.append(y[i])
    X_seq = np.array(seqs_X, dtype=np.float32)
    y_seq = np.array(seqs_y, dtype=np.float32) if y is not None else None
    return X_seq, y_seq


class LSTMPredictor:
    """LSTM excess-return predictor.

    Falls back to simple linear model if PyTorch unavailable.
    """

    def __init__(
        self,
        vol_target: float = VOL_TARGET,
        seq_len: int = SEQ_LEN,
        hidden: int = 64,
        layers: int = 2,
        dropout: float = 0.2,
        epochs: int = 30,
        lr: float = 1e-3,
        batch: int = 64,
        seed: int = 42,
    ):
        self.vol_target = vol_target
        self.seq_len = seq_len
        self.hidden = hidden
        self.layers = layers
        self.dropout = dropout
        self.epochs = epochs
        self.lr = lr
        self.batch = batch
        self.seed = seed

        self.feature_cols_: list[str] = []
        self._mean: np.ndarray | None = None
        self._std: np.ndarray | None = None
        self._train_ret_std: float = 0.15
        self._net: _LSTMNet | None = None
        self._pytorch_available = False

        try:
            import torch  # noqa: F401
            self._pytorch_available = True
        except ImportError:
            print("  PyTorch not found — LSTMPredictor using Ridge fallback")

    def _normalise(self, X: np.ndarray, fit: bool = False) -> np.ndarray:
        if fit:
            self._mean = np.nanmean(X, axis=0)
            self._std = np.nanstd(X, axis=0) + 1e-8
        X = (X - self._mean) / self._std
        return np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)

    def fit(
        self,
        train_df: pd.DataFrame,
        feature_cols: list[str],
        val_df: pd.DataFrame | None = None,
    ) -> "LSTMPredictor":
        self.feature_cols_ = feature_cols
        X_raw = train_df[feature_cols].values.astype(np.float32)
        y_raw = train_df["y"].values.astype(np.float32)

        if "ret_1d" in train_df.columns:
            self._train_ret_std = float(train_df["ret_1d"].std() * np.sqrt(TRADING_DAYS) or 0.15)

        X = self._normalise(X_raw, fit=True)

        if self._pytorch_available:
            self._net = _LSTMNet(len(feature_cols), self.hidden, self.layers, self.dropout, self.seed)
            X_seq, y_seq = _make_sequences(X, y_raw, self.seq_len)
            if len(X_seq) > self.batch:
                self._net.fit(X_seq, y_seq, self.epochs, self.lr, self.batch)
            else:
                print(f"  LSTM: insufficient sequences ({len(X_seq)}), using Ridge fallback")
                self._pytorch_available = False

        if not self._pytorch_available:
            from sklearn.linear_model import Ridge
            self._fallback = Ridge(alpha=1.0)
            self._fallback.fit(X, y_raw)

        return self

    def predict_raw(self, df: pd.DataFrame) -> np.ndarray:
        X_raw = df[self.feature_cols_].values.astype(np.float32)
        X = self._normalise(X_raw, fit=False)

        if self._pytorch_available and self._net is not None:
            X_seq, _ = _make_sequences(X, None, self.seq_len)
            if len(X_seq) == 0:
                return np.zeros(len(df))
            preds = self._net.predict(X_seq)
            # Pad beginning with zeros (no sequence history)
            return np.concatenate([np.zeros(self.seq_len), preds])
        else:
            return self._fallback.predict(X)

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
