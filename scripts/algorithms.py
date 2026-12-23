"""Deterministic algorithms shared by the timelapse workflow."""

import hashlib
import json
from pathlib import Path

import numpy as np

CACHE_ALGORITHM_VERSION = "2026-12-23-first-batch-v2"


def robust_local_trend(values, radius=2, iterations=3):
    """Estimate a local brightness trend while rejecting short flickers."""
    y = np.asarray(values, dtype=float)
    if y.ndim != 1 or len(y) < 2 or not np.isfinite(y).all():
        raise ValueError("去闪亮度曲线必须是一维有限数组")
    if not isinstance(radius, int) or radius < 1:
        raise ValueError("去闪窗口半径至少为 1")
    trend = np.empty_like(y)
    for i in range(len(y)):
        lo, hi = max(0, i - radius), min(len(y), i + radius + 1)
        x = np.arange(lo, hi, dtype=float) - i
        sample = y[lo:hi]
        keep = np.ones(len(sample), dtype=bool)
        coef = np.array([sample.mean(), 0.0])
        for _ in range(max(1, iterations)):
            if keep.sum() < 2:
                break
            design = np.column_stack((np.ones(keep.sum()), x[keep]))
            coef, *_ = np.linalg.lstsq(design, sample[keep], rcond=None)
            residual = sample - (coef[0] + coef[1] * x)
            mad = np.median(np.abs(residual[keep] - np.median(residual[keep])))
            threshold = max(0.05, 3.0 * 1.4826 * mad)
            next_keep = np.abs(residual) <= threshold
            if next_keep.sum() < 2 or np.array_equal(next_keep, keep):
                break
            keep = next_keep
        trend[i] = coef[0]
    return trend


def deflicker_corrections(values, radius=2, maximum=0.25):
    values = np.asarray(values, dtype=float)
    trend = robust_local_trend(values, radius)
    correction = np.clip(trend - values, -maximum, maximum)
    return correction, trend, values - trend


def settings_hash(settings):
    encoded = json.dumps(settings, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def source_key(path, settings):
    path = Path(path).resolve(strict=True)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    payload = (CACHE_ALGORITHM_VERSION + "|" + str(path) + "|" +
               digest.hexdigest() + "|" + settings_hash(settings))
    return hashlib.sha256(payload.encode()).hexdigest()
