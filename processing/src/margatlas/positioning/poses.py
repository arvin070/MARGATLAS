"""Quality-aware positioning (M10): smartphone GNSS uncertainty per axis.

sigma = max(M04 smoothed sigma, h_acc / 1.51, floor). Android reports h_acc as the 68 % horizontal radius; for a
circular 2-D Gaussian that radius is 1.51 sigma. The floor (default 1.0 m) reflects that smartphone GNSS is metre-
level at best (multipath, single frequency, correlated errors): no centimetre-level positioning is claimed, and
smoothing / repetition never reduce the stated per-axis sigma below it.
"""

from __future__ import annotations

import math


def quality_sigma(smoothed_sigma_m: float | None, h_acc_m: float | None, floor_m: float = 1.0) -> float:
    vals = [floor_m]
    if smoothed_sigma_m is not None and math.isfinite(smoothed_sigma_m):
        vals.append(smoothed_sigma_m)
    if h_acc_m is not None and math.isfinite(h_acc_m):
        vals.append(h_acc_m / 1.51)
    return float(max(vals))
