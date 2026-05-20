"""Hull Tactical Kaggle competition — end-to-end pipeline.

Usage:
    # Download + run with ensemble (default):
    python -m kaggle.pipeline --download --data-dir data/hull

    # Data already downloaded:
    python -m kaggle.pipeline --data-dir data/hull

    # XGBoost only (fast):
    python -m kaggle.pipeline --data-dir data/hull --model xgb

    # Skip walk-forward:
    python -m kaggle.pipeline --data-dir data/hull --no-validate
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "python"))

from kaggle.data_adapter import download, to_bars_parquet
from kaggle.feature_engineer import FeatureEngineer
from kaggle.predictor import ReturnPredictor
from kaggle.elastic_net_predictor import ElasticNetPredictor
from kaggle.lstm_predictor import LSTMPredictor
from kaggle.ensemble import EnsemblePredictor
from kaggle.backtest_bridge import KaggleBacktestBridge, compute_modified_sharpe
from kaggle.submission import generate_submission

import pandas as pd


_MODEL_MAP = {
    "xgb": ReturnPredictor,
    "enet": ElasticNetPredictor,
    "lstm": LSTMPredictor,
    "ensemble": EnsemblePredictor,
}


def run(
    data_dir: Path,
    output_dir: Path,
    download_data: bool = False,
    validate: bool = True,
    model_type: str = "ensemble",
    vol_target: float = 0.15,
    num_windows: int = 5,
    seed: int = 42,
) -> Path:
    """Full pipeline: data → features → model → validation → submission."""

    # ── 1. Data ───────────────────────────────────────────────────────────────
    processed_dir = output_dir / "processed"
    processed_dir.mkdir(parents=True, exist_ok=True)

    train_parquet = processed_dir / "train_bars.parquet"
    test_parquet = processed_dir / "test_bars.parquet"

    if download_data:
        print("Downloading Kaggle data...")
        raw_dir = download(data_dir)
    else:
        raw_dir = data_dir

    if not train_parquet.exists() or not test_parquet.exists():
        print("Converting raw CSVs to parquet...")
        train_parquet, test_parquet = to_bars_parquet(raw_dir, processed_dir)
    else:
        print(f"Cached parquet found: {train_parquet.name}, {test_parquet.name}")

    # ── 2. Features ───────────────────────────────────────────────────────────
    print("\nBuilding features (Hull Tactical signal set)...")
    train_raw = pd.read_parquet(train_parquet)
    test_raw = pd.read_parquet(test_parquet)

    fe = FeatureEngineer()
    train_feat = fe.fit_transform(train_raw)
    test_feat = fe.transform(test_raw)
    print(f"  Train: {train_feat.shape}  Test: {test_feat.shape}")
    print(f"  Features ({len(fe.X_cols)}): {fe.X_cols[:6]} ...")

    # ── 3. Walk-forward validation ────────────────────────────────────────────
    if validate:
        print(f"\nWalk-forward validation ({num_windows} windows, modified Sharpe gate)...")
        bridge = KaggleBacktestBridge(num_windows=num_windows, vol_target=vol_target)
        analysis = bridge.run(
            str(train_parquet), fe,
            ReturnPredictor(vol_target=vol_target, seed=seed),  # XGBoost for validation speed
        )
        status = "PASSED" if analysis.passed else "FAILED"
        print(f"  Walk-forward {status} — avg OOS Sharpe: {analysis.avg_test_sharpe:.3f}")

    # ── 4. Final model on full training data ──────────────────────────────────
    print(f"\nFitting final model: {model_type}")
    n_blend = max(20, int(len(train_feat) * 0.15))
    n_val = max(20, int(len(train_feat) * 0.10))
    fit_df = train_feat.iloc[:-(n_blend + n_val)]
    blend_df = train_feat.iloc[-(n_blend + n_val):-n_val]
    val_df = train_feat.iloc[-n_val:]

    if model_type == "ensemble":
        predictor = EnsemblePredictor(vol_target=vol_target, seed=seed)
        predictor.fit(fit_df, fe.X_cols, blend_df=blend_df)
    elif model_type == "xgb":
        predictor = ReturnPredictor(vol_target=vol_target, seed=seed)
        predictor.fit(fit_df, fe.X_cols, val_df=blend_df)
    elif model_type == "enet":
        predictor = ElasticNetPredictor(vol_target=vol_target, seed=seed)
        predictor.fit(fit_df, fe.X_cols)
        if hasattr(predictor, "coef_series"):
            top = predictor.coef_series().head(8)
            print(f"  Top ElasticNet features:\n{top.to_string()}")
    elif model_type == "lstm":
        predictor = LSTMPredictor(vol_target=vol_target, seed=seed)
        predictor.fit(fit_df, fe.X_cols, val_df=blend_df)
    else:
        raise ValueError(f"Unknown model: {model_type}")

    # Val sanity check
    val_pos = predictor.predict_position(val_df)
    val_ret = val_df["y"]
    val_stats = compute_modified_sharpe(val_pos, val_ret, vol_target)
    print(
        f"  Val Sharpe={val_stats['sharpe_ratio']:.3f}  "
        f"Ann.Ret={val_stats['annualised_return']:.2%}  "
        f"MaxDD={val_stats['max_drawdown']:.2%}  "
        f"Vol={val_stats['annualised_vol']:.2%}"
    )

    # ── 5. Test predictions → submission ──────────────────────────────────────
    print("\nGenerating test predictions...")
    test_positions = predictor.predict_position(test_feat)

    submission_path = output_dir / "submission.csv"
    generate_submission(test_feat, test_positions, submission_path)

    print(f"\nDone → {submission_path}")
    return submission_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Hull Tactical Kaggle Pipeline")
    parser.add_argument("--data-dir", type=Path, default=Path("data/hull"))
    parser.add_argument("--output-dir", type=Path, default=Path("output/hull"))
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--no-validate", action="store_true")
    parser.add_argument(
        "--model", choices=["xgb", "enet", "lstm", "ensemble"], default="ensemble"
    )
    parser.add_argument("--vol-target", type=float, default=0.15)
    parser.add_argument("--windows", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    run(
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        download_data=args.download,
        validate=not args.no_validate,
        model_type=args.model,
        vol_target=args.vol_target,
        num_windows=args.windows,
        seed=args.seed,
    )


if __name__ == "__main__":
    main()
