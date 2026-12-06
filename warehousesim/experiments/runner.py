"""Replications, parameter sweeps and paired comparisons.

Common random numbers: every variant of one replication uses the SAME workload (seed) and the same
named RNG streams, so differences between variants are not drowned in sampling noise."""
from __future__ import annotations

import itertools
import os
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache

import numpy as np
import pandas as pd
from scipy import stats

from ..analysis.kpis import kpis
from ..api import run
from ..data.synthetic import generate
from ..model.layout import Layout
from ..scenarios import Scenario

DEFAULT_METRICS = ["on_time_rate", "lead_time_h_mean", "lead_time_h_p95", "walked_km_total",
                   "walked_km_picker", "walked_km_driver", "putaway_wait_min_mean", "aisle_wait_h_total", "util_picker", "util_driver", "util_packer"]


def set_path(sc: Scenario, path: str, value) -> None:
    """set_path(sc, 'strategies.putaway', 'abc') ; set_path(sc, 'staffing', (pickers, drivers, packers))"""
    obj = sc
    *parents, leaf = path.split(".")
    for p in parents:
        obj = getattr(obj, p)
    setattr(obj, leaf, value)


def make_variants(base: Scenario, grid: dict[str, list]) -> list[tuple[dict, Scenario]]:
    """Cartesian product of dotted-path settings. Key 'staffing' takes (pickers, drivers, packers)."""
    out = []
    for combo in itertools.product(*grid.values()):
        sc = base.model_copy(deep=True)
        label = {}
        for k, v in zip(grid, combo):
            if k == "staffing":
                sc = sc.with_staffing(*v)
                label[k] = "/".join(map(str, v))
            else:
                set_path(sc, k, v)
                label[k] = v if isinstance(v, str) else str(v)
        out.append((label, sc))
    return out


@lru_cache(maxsize=8)
def _workload(cfg_json: str, seed: int):
    from ..data.synthetic import SyntheticConfig
    return generate(SyntheticConfig.model_validate_json(cfg_json), seed)


@lru_cache(maxsize=4)
def _layout(cfg_json: str):
    from ..model.layout import LayoutConfig
    return Layout(LayoutConfig.model_validate_json(cfg_json))


def _one(args):
    sc_json, seed, label = args
    sc = Scenario.model_validate_json(sc_json)
    sc.seed = seed
    wl = _workload(sc.workload.model_dump_json(), seed)
    ev, wh = run(sc, wl, _layout(sc.layout.model_dump_json()))
    return {**label, "seed": seed, **kpis(ev, wh.t_end)}


def sweep(base: Scenario, grid: dict[str, list], seeds=(1,), processes: int | None = None,
          progress=None) -> pd.DataFrame:
    """One row per (variant, seed)."""
    jobs = [(sc.model_dump_json(), seed, label) for label, sc in make_variants(base, grid) for seed in seeds]
    procs = processes if processes is not None else min(os.cpu_count() or 1, len(jobs))
    rows = []
    if procs <= 1:
        for i, j in enumerate(jobs):
            rows.append(_one(j))
            if progress:
                progress((i + 1) / len(jobs))
    else:
        with ProcessPoolExecutor(procs) as ex:
            for i, r in enumerate(ex.map(_one, jobs)):
                rows.append(r)
                if progress:
                    progress((i + 1) / len(jobs))
    return pd.DataFrame(rows)


def summarize(df: pd.DataFrame, keys: list[str], metrics=DEFAULT_METRICS, conf=0.95) -> pd.DataFrame:
    """Mean and CI half-width per variant over replications (t-distribution)."""
    out = []
    for lab, g in df.groupby(keys, sort=False):
        lab = lab if isinstance(lab, tuple) else (lab,)
        row = dict(zip(keys, lab), n=len(g))
        for m in metrics:
            if m not in g:
                continue
            x = g[m].dropna().to_numpy(float)
            row[m] = x.mean() if len(x) else np.nan
            row[m + "_ci"] = (stats.t.ppf((1 + conf) / 2, len(x) - 1) * x.std(ddof=1) / np.sqrt(len(x))
                              if len(x) > 1 else np.nan)
        out.append(row)
    return pd.DataFrame(out)


def paired_diff(df: pd.DataFrame, keys: list[str], baseline: tuple, metric: str, conf=0.95) -> pd.DataFrame:
    """Per variant: mean difference to `baseline` over matched seeds, with CI (paired t)."""
    key = df[keys].astype(str).agg("|".join, axis=1) if len(keys) > 1 else df[keys[0]].astype(str)
    df = df.assign(_k=key)
    bk = "|".join(map(str, baseline))
    b = df[df._k == bk].set_index("seed")[metric]
    rows = []
    for k, g in df.groupby("_k", sort=False):
        d = (g.set_index("seed")[metric] - b).dropna().to_numpy(float)
        hw = stats.t.ppf((1 + conf) / 2, len(d) - 1) * d.std(ddof=1) / np.sqrt(len(d)) if len(d) > 1 else np.nan
        rows.append(dict(variant=k, mean_diff=d.mean() if len(d) else np.nan, ci=hw,
                         significant=bool(len(d) > 1 and abs(d.mean()) > hw)))
    return pd.DataFrame(rows)
