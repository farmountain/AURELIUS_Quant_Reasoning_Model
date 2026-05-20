"""Download Hull Tactical Kaggle data and convert to AURELIUS Bar format."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pandas as pd


COMPETITION = "hull-tactical-market-prediction"
SYMBOL = "SPY"  # proxy for S&P 500


def download(output_dir: Path) -> Path:
    """Download competition data via Kaggle CLI.

    Requires KAGGLE_USERNAME and KAGGLE_KEY env vars (or ~/.kaggle/kaggle.json).

    Returns path to extracted directory.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [sys.executable, "-m", "kaggle", "competitions", "download",
         "-c", COMPETITION, "-p", str(output_dir), "--unzip"],
        check=True,
    )
    return output_dir


def load_raw(data_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load raw train/test CSVs from competition directory.

    Returns (train_df, test_df).
    """
    # Try common file name patterns
    for fname in ("train.csv", "training.csv", "train_data.csv"):
        p = data_dir / fname
        if p.exists():
            train = pd.read_csv(p)
            break
    else:
        csvs = list(data_dir.glob("*.csv"))
        # Largest CSV is typically train
        train = pd.read_csv(sorted(csvs, key=lambda f: f.stat().st_size, reverse=True)[0])

    for fname in ("test.csv", "test_data.csv"):
        p = data_dir / fname
        if p.exists():
            test = pd.read_csv(p)
            break
    else:
        csvs = list(data_dir.glob("*.csv"))
        test = pd.read_csv(sorted(csvs, key=lambda f: f.stat().st_size)[0])

    return train, test


def _normalise(df: pd.DataFrame, symbol: str = SYMBOL) -> pd.DataFrame:
    """Normalise raw competition dataframe to AURELIUS Bar + hull signal columns.

    Handles common column name variants from Kaggle competitions.
    Expected output columns:
      timestamp (unix ms int64), symbol (str),
      open, high, low, close, volume (float64),
      + any remaining columns kept as hull_signal_* features.
    """
    df = df.copy()

    # --- date → unix ms timestamp ---
    date_col = next(
        (c for c in df.columns if c.lower() in ("date", "datetime", "time", "ds")),
        None,
    )
    if date_col:
        df["timestamp"] = (
            pd.to_datetime(df[date_col]).astype("int64") // 1_000_000
        )
        df = df.drop(columns=[date_col])
    elif "timestamp" not in df.columns:
        df["timestamp"] = pd.RangeIndex(len(df)) * 86_400_000  # synthetic daily

    # --- OHLCV ---
    rename = {}
    for col in df.columns:
        lc = col.lower()
        if lc == "open":
            rename[col] = "open"
        elif lc == "high":
            rename[col] = "high"
        elif lc == "low":
            rename[col] = "low"
        elif lc in ("close", "adj_close", "adj close", "price"):
            rename[col] = "close"
        elif lc == "volume":
            rename[col] = "volume"
    df = df.rename(columns=rename)

    for col in ("open", "high", "low", "close", "volume"):
        if col not in df.columns:
            if col in ("open", "high", "low") and "close" in df.columns:
                df[col] = df["close"]  # synthetic; feature_engineer will compute returns
            elif col == "volume":
                df[col] = 0.0

    df["symbol"] = symbol

    # Rename remaining unknown numeric columns to hull_signal_*
    core = {"timestamp", "symbol", "open", "high", "low", "close", "volume"}
    extra = [c for c in df.columns if c not in core]
    hull_rename = {c: f"hull_signal_{i}" for i, c in enumerate(extra)}
    df = df.rename(columns=hull_rename)

    df = df.sort_values("timestamp").reset_index(drop=True)
    return df


def to_bars_parquet(
    data_dir: Path,
    output_dir: Path,
) -> tuple[Path, Path]:
    """Convert raw CSVs to normalised parquet files.

    Returns (train_parquet_path, test_parquet_path).
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    train_raw, test_raw = load_raw(data_dir)

    train_df = _normalise(train_raw)
    test_df = _normalise(test_raw)

    # Preserve original row ids from test set for submission
    if "id" in test_raw.columns:
        test_df["row_id"] = test_raw["id"].values
    elif "row_id" in test_raw.columns:
        test_df["row_id"] = test_raw["row_id"].values
    else:
        test_df["row_id"] = [f"row_{i}" for i in range(len(test_df))]

    train_path = output_dir / "train_bars.parquet"
    test_path = output_dir / "test_bars.parquet"
    train_df.to_parquet(train_path, index=False)
    test_df.to_parquet(test_path, index=False)

    print(f"Train: {len(train_df)} rows → {train_path}")
    print(f"Test : {len(test_df)} rows → {test_path}")
    return train_path, test_path
