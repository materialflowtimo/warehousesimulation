"""Statistics for the strategy comparison: mean ± 95 % CI per variant and paired differences by seed."""
from __future__ import annotations

import numpy as np
import pandas as pd


def _t(n: int, conf: float = 0.95) -> float:
    """Two-sided Student-t quantile for n observations."""
    if n < 2:
        return float("nan")
    try:
        from scipy import stats
        return float(stats.t.ppf((1 + conf) / 2, n - 1))
    except Exception:                                   # normal approximation if scipy is missing
        return 1.96


def half_width(x, conf: float = 0.95) -> float:
    """Half-width of the confidence interval of the mean (t-distribution); NaN for fewer than 2 values."""
    x = pd.Series(x).dropna()
    return float(_t(len(x), conf) * x.std(ddof=1) / np.sqrt(len(x))) if len(x) > 1 else float("nan")


def summarize(raw: pd.DataFrame, metrics: list[str]) -> pd.DataFrame:
    """One row per variant: runs, mean and 95 % half-width of every metric (order of first appearance)."""
    rows = []
    for v, g in raw.groupby("variant", sort=False):
        r = {"variant": v, "runs": len(g)}
        for m in metrics:
            r[m] = g[m].mean()
            r[m + " ±95%"] = half_width(g[m])
        rows.append(r)
    return pd.DataFrame(rows)


def paired_vs_first(raw: pd.DataFrame, metric: str, rel_precision: float = 0.1) -> pd.DataFrame:
    """Difference of every variant to the first one, paired by seed: mean, 95 % half-width, clear?, seeds needed."""
    wide = raw.pivot_table(index="seed", columns="variant", values=metric, sort=False)
    base = raw.variant.iloc[0]
    rows = []
    for v in wide.columns:
        if v == base:
            continue
        d = (wide[v] - wide[base]).dropna()
        n = len(d)
        if n < 2:
            continue
        mean, sd = float(d.mean()), float(d.std(ddof=1))
        hw = float(_t(n) * sd / np.sqrt(n))
        need = float(np.ceil((_t(n) * sd / (rel_precision * abs(mean))) ** 2)) if mean and sd > 0 else float("nan")
        rows.append({"variant": v, "seeds": n, "difference": mean, "±95%": hw,
                     "difference %": 100 * mean / wide[base].mean() if wide[base].mean() else float("nan"),
                     "clear": "yes" if abs(mean) > hw else "no", "seeds needed": need})
    return pd.DataFrame(rows)
