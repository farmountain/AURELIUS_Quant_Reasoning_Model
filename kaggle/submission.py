"""Generate Kaggle submission CSV from model predictions."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


def generate_submission(
    test_feat_df: pd.DataFrame,
    positions: pd.Series,
    output_path: Path,
    clip: float = 1.5,
) -> pd.DataFrame:
    """Build submission CSV.

    Competition expects a signal per row in test set.
    Columns: row_id, signal

    Args:
        test_feat_df: Feature dataframe (must have 'row_id' column or integer index).
        positions: Vol-scaled positions aligned to test_feat_df index.
        output_path: Where to write submission.csv.
        clip: Clip positions to [-clip, clip] (safety).
    """
    positions = positions.clip(-clip, clip)

    if "row_id" in test_feat_df.columns:
        row_ids = test_feat_df["row_id"].values
    else:
        row_ids = [f"row_{i}" for i in range(len(test_feat_df))]

    sub = pd.DataFrame({
        "row_id": row_ids,
        "signal": positions.values,
    })

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sub.to_csv(output_path, index=False)
    print(f"Submission: {len(sub)} rows → {output_path}")
    _describe_submission(sub)
    return sub


def _describe_submission(sub: pd.DataFrame) -> None:
    sig = sub["signal"]
    long_pct = (sig > 0).mean() * 100
    short_pct = (sig < 0).mean() * 100
    flat_pct = (sig == 0).mean() * 100
    print(
        f"  signal: mean={sig.mean():.4f}  std={sig.std():.4f}  "
        f"min={sig.min():.4f}  max={sig.max():.4f}"
    )
    print(f"  long={long_pct:.1f}%  short={short_pct:.1f}%  flat={flat_pct:.1f}%")
