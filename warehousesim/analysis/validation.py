"""Compare a simulation run against the observed outcome (RealLog). Everything is computed from the
same order/task tables, so it works identically for simulated and real data."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy import stats

from ..data.synthetic import DAY
from .kpis import order_table


@dataclass
class Validation:
    summary: pd.DataFrame      # metric, real, sim, rel_error, ok
    daily: pd.DataFrame        # day, real_shipped, sim_shipped, real_backlog, sim_backlog
    tasks: pd.DataFrame        # kind, real_mean_s, sim_mean_s, rel_error
    ks: float
    ks_p: float

    @property
    def passed(self) -> bool:
        return bool(self.summary.ok.all())


def _daily(arrived, shipped, days):
    out = []
    for d in range(days):
        lo, hi = d * DAY, (d + 1) * DAY
        out.append(dict(day=d, shipped=int(((shipped >= lo) & (shipped < hi)).sum()),
                        backlog=int(((arrived < hi) & ~(shipped < hi)).sum())))   # open at end of day
    return pd.DataFrame(out)


def validate(real, ev: pd.DataFrame, tol: float = 0.15) -> Validation:
    """real: RealLog; ev: simulation event log. `tol`: allowed relative error per metric."""
    so = order_table(ev)
    ro = real.orders.set_index("order_id")
    both = ro.join(so[["shipped"]].rename(columns={"shipped": "sim_shipped"}), how="inner")
    both = both.dropna(subset=["shipped", "sim_shipped"])
    r_lead = (both.shipped - both.arrived) / 3600
    s_lead = (both.sim_shipped - both.arrived) / 3600
    ks = stats.ks_2samp(r_lead, s_lead)
    rows = []

    def add(name, r, s, tol_=tol, absolute=False):
        err = abs(s - r) if absolute else (abs(s - r) / abs(r) if r else np.nan)
        rows.append(dict(metric=name, real=r, sim=s, rel_error=err, ok=bool(err <= tol_)))

    add("orders shipped (matched)", float(len(both)), float(len(both)), absolute=True)
    add("lead time mean [h]", r_lead.mean(), s_lead.mean())
    for q in (0.5, 0.9, 0.95):
        add(f"lead time P{int(q*100)} [h]", r_lead.quantile(q), s_lead.quantile(q))
    r_on = (both.shipped <= ro.loc[both.index].get("due", both.shipped + 1)).mean() if "due" in ro else np.nan
    days = int(np.ceil(max(both.shipped.max(), both.sim_shipped.max()) / DAY))
    dr, ds = _daily(both.arrived, both.shipped, days), _daily(both.arrived, both.sim_shipped, days)
    daily = pd.DataFrame(dict(day=dr.day, real_shipped=dr.shipped, sim_shipped=ds.shipped,
                              real_backlog=dr.backlog, sim_backlog=ds.backlog))
    nz = daily.real_shipped > 0
    mape = float((abs(daily.sim_shipped - daily.real_shipped)[nz] / daily.real_shipped[nz]).mean())
    rows.append(dict(metric="daily shipped MAPE", real=0.0, sim=mape, rel_error=mape, ok=bool(mape <= tol)))
    rows.append(dict(metric="KS distance of lead times", real=0.0, sim=float(ks.statistic),
                     rel_error=float(ks.statistic), ok=bool(ks.statistic <= tol)))
    trows = []
    if real.tasks is not None:
        te = ev[ev.event == "task_end"].groupby("info").duration.mean()
        for kind, g in real.tasks.groupby("kind"):
            if kind in te.index:
                trows.append(dict(kind=kind, real_mean_s=g.dur.mean(), sim_mean_s=te[kind],
                                  rel_error=abs(te[kind] - g.dur.mean()) / g.dur.mean()))
    tasks = pd.DataFrame(trows)
    for r in trows:
        rows.append(dict(metric=f"task duration {r['kind']} [s]", real=r["real_mean_s"], sim=r["sim_mean_s"],
                         rel_error=r["rel_error"], ok=bool(r["rel_error"] <= tol)))
    return Validation(pd.DataFrame(rows), daily, tasks, float(ks.statistic), float(ks.pvalue))
