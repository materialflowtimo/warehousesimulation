"""Small optimisers on top of the sweep runner (exhaustive over small grids, with replications)."""
from __future__ import annotations

import pandas as pd

from ..scenarios import Scenario
from .runner import summarize, sweep


def min_staffing(base: Scenario, pickers=(1, 2, 3, 4), drivers=(1, 2), packers=(1, 2), seeds=(1, 2),
                 target_on_time=0.98, max_p95_h=None, progress=None):
    """Smallest crew (per shift) that reaches the target. Returns (table, best_row or None).
    Cost = heads per shift; ties broken by mean lead time."""
    grid = {"staffing": [(p, d, k) for p in pickers for d in drivers for k in packers]}
    df = sweep(base, grid, seeds=seeds, progress=progress)
    t = summarize(df, ["staffing"])
    t["heads"] = t.staffing.map(lambda s: sum(map(int, s.split("/"))))
    t["feasible"] = t.on_time_rate >= target_on_time
    if max_p95_h is not None:
        t["feasible"] &= t.lead_time_h_p95 <= max_p95_h
    t = t.sort_values(["feasible", "heads", "lead_time_h_mean"], ascending=[False, True, True]).reset_index(drop=True)
    best = t.iloc[0] if t.feasible.any() else None
    return t, best


def best_strategy(base: Scenario, grid: dict[str, list], seeds=(1, 2), target_on_time=0.98,
                  minimize="walked_km_total", progress=None) -> pd.DataFrame:
    """Rank strategy combinations: feasible (on-time) first, then smallest `minimize`."""
    df = sweep(base, grid, seeds=seeds, progress=progress)
    t = summarize(df, list(grid))
    t["feasible"] = t.on_time_rate >= target_on_time
    return t.sort_values(["feasible", minimize], ascending=[False, True]).reset_index(drop=True)
