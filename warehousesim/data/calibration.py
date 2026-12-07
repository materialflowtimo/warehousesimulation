"""Calibrate model parameters to observed data."""
from __future__ import annotations

import numpy as np

from ..api import run
from ..scenarios import Scenario, Times
from .synthetic import DAY, SyntheticConfig, Workload

KIND_FIELDS = {
    "pick": ["pick_base", "pick_per_unit"],
    "putaway": ["putaway_pickup", "putaway_store"],
    "pack": ["pack_base", "pack_per_line"],
    "return_check": ["return_inspect"],
    "depalletize": ["depal_base", "depal_per_unit"],
    "putaway_shelf": ["shelf_store"],
    "pick_forklift": ["pick_racking_base", "pick_racking_per_unit"],
    "pick_team": ["pick_heavy_per_unit"],
    "deliver": ["deliver_handover"],
}


def sim_task_means(ev) -> dict[str, float]:
    te = ev[ev.event == "task_end"]
    return te.groupby("info").duration.mean().to_dict()


def calibrate_times(sc: Scenario, wl: Workload, real_tasks, iterations: int = 4, damping: float = 0.8,
                    layout=None):
    """Fixed-point iteration: scale the handling times of each task kind until the simulated mean task
    duration matches the observed one (walking is modelled separately, so only handling is scaled).
    Returns (Times, history)."""
    real = real_tasks.groupby("kind").dur.mean().to_dict()
    sc = sc.model_copy(deep=True)
    history = []
    for it in range(iterations + 1):
        ev, wh = run(sc, wl, layout)
        sim = sim_task_means(ev)
        history.append({k: (sim.get(k, np.nan), real[k]) for k in real if k in KIND_FIELDS})
        if it == iterations:
            break
        for kind, (s, r) in history[-1].items():
            if not (s > 0):
                continue
            f = float(np.clip(1 + damping * (r / s - 1), 0.3, 3.0))
            for fld in KIND_FIELDS[kind]:
                setattr(sc.times, fld, getattr(sc.times, fld) * f)
    return sc.times, history


def fit_synthetic_config(wl: Workload) -> SyntheticConfig:
    """Parameters of the synthetic generator that resemble the observed workload."""
    tod = (wl.orders.drop_duplicates("order_id").ts % DAY) / 3600
    n_orders = wl.orders.order_id.nunique()
    return SyntheticConfig(
        days=int(wl.horizon // DAY), orders=int(n_orders), skus=len(wl.skus),
        open_hour=float(np.floor(tod.quantile(0.01))), close_hour=float(np.ceil(tod.quantile(0.99))),
        cutoff_hour=float(((wl.orders.due_ts % DAY).median()) / 3600),
        return_rate=float(len(wl.returns) / max(1, len(wl.orders))))
