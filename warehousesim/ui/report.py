"""Build a self-contained static report (HTML + frames.json) from a simulation run.

    python -m warehousesim.ui.report reports/phase1
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np

from ..analysis.kpis import kpis, order_table, queue_series, worker_table
from ..api import run
from ..data.synthetic import DAY, generate
from ..model.layout import Layout
from ..scenarios import Scenario, WorkerGroup
from .replay import Replay

STATES = ["idle", "pick", "putaway", "pack", "return_check"]


def scenario(pickers=3, drivers=1, packers=2, **strat) -> Scenario:
    sc = Scenario()
    sc.workers = [
        WorkerGroup(role="picker", count=pickers, skills=["pick", "return_check"], shift=(6, 14)),
        WorkerGroup(role="picker", count=pickers, skills=["pick", "return_check"], shift=(14, 22)),
        WorkerGroup(role="driver", count=drivers, skills=["putaway"], start="IN", shift=(6, 14)),
        WorkerGroup(role="driver", count=drivers, skills=["putaway"], start="IN", shift=(14, 22)),
        WorkerGroup(role="packer", count=packers, skills=["pack"], shift=(6, 14)),
        WorkerGroup(role="packer", count=packers, skills=["pack"], shift=(14, 22)),
    ]
    for k, v in strat.items():
        setattr(sc.strategies, k, v)
    return sc


def frames_for(ev, wh, day: int, start_h: float, minutes: int, step: int):
    rp = Replay(ev, wh.layout)
    lay = wh.layout
    storage = [i for i, n in enumerate(lay.names) if lay.meta[n]["zone"] == "storage"]
    shift = {w.id: w.shift for w in wh.workers}
    tc = ev[ev.event == "task_created"]
    ts = ev[ev.event == "task_start"]
    kinds = ["pick", "putaway", "pack", "return_check"]
    cr = {k: np.sort(tc[tc["info"] == k].ts.to_numpy()) for k in kinds}
    st = {k: np.sort(ts[ts["info"] == k].ts.to_numpy()) for k in kinds}
    out = []
    t0 = day * DAY + start_h * 3600
    for t in range(int(t0), int(t0 + minutes * 60), step):
        pos = rp.positions(float(t))
        w = []
        for r in pos.itertuples():
            h = (t % DAY) / 3600
            on = shift[r.worker][0] <= h < shift[r.worker][1]
            s = STATES.index(r.state) if r.state in STATES else 0
            w.append([round(r.y, 1), round(r.x, 1), s if (on or s) else -1])   # rotated: x'=y, y'=x
        fill = rp.fill(float(t))[storage]
        q = [int(np.searchsorted(cr[k], t, "right") - np.searchsorted(st[k], t, "right")) for k in kinds]
        out.append(dict(t=t, w=w, f=[round(float(v) * 100, 1) for v in fill], q=q))
    return out, [w.id for w in wh.workers], storage


def build(outdir: str):
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    base = scenario()
    wl = generate(base.workload, base.seed)
    lay = Layout(base.layout)

    t = time.time()
    ev, wh = run(base, wl, lay)
    H = wh.t_end
    K = kpis(ev, H)
    wt = worker_table(ev, H)
    ot = order_table(ev).dropna(subset=["shipped"])
    hist, edges = np.histogram(ot.lead_h.clip(upper=47.99), bins=24, range=(0, 48))
    q = queue_series(ev, 3600.0)
    qd = {k: [int(v) for v in q[k].reindex(np.arange(0, int(H // 3600) * 3600, 3600)).ffill().fillna(0)]
          for k in ["pick", "putaway", "pack", "return_check"] if k in q}

    frames, wids, storage = frames_for(ev, wh, day=8, start_h=9.0, minutes=90, step=30)
    snodes = [[round(float(lay.xy[i, 1]), 1), round(float(lay.xy[i, 0]), 1)] for i in storage]
    nodes = [[round(float(lay.xy[i, 1]), 1), round(float(lay.xy[i, 0]), 1), lay.names[i], lay.meta[lay.names[i]]["zone"]]
             for i in range(len(lay.names))]
    edges_xy = [[round(float(lay.xy[lay.index[a], 1]), 1), round(float(lay.xy[lay.index[a], 0]), 1),
                 round(float(lay.xy[lay.index[b], 1]), 1), round(float(lay.xy[lay.index[b], 0]), 1)]
                for a, b in lay.graph.edges]

    # strategy comparison on identical workload + seed
    rows = []
    combos = [(p, d, "nearest_neighbor") for p in ("random", "nearest", "abc") for d in ("fifo", "nearest", "edd")]
    combos.append(("nearest", "nearest", "s_shape"))
    for p, d, r in combos:
        e2, wh2 = run(scenario(putaway=p, dispatching=d, routing=r), wl, lay)
        k = kpis(e2, wh2.t_end)
        rows.append(dict(putaway=p, dispatching=d, routing=r, on_time=k["on_time_rate"],
                         lead=k["lead_time_h_mean"], p95=k["lead_time_h_p95"], km=k["walked_km_total"],
                         pwait=k["putaway_wait_min_mean"], u_pick=k["util_picker"], u_drv=k["util_driver"],
                         u_pack=k["util_packer"], short=k["lines_short"]))
    staff = []
    for pk in (1, 2, 3):
        e2, wh2 = run(scenario(pickers=pk), wl, lay)
        k = kpis(e2, wh2.t_end)
        staff.append(dict(pickers=pk, on_time=k["on_time_rate"], lead=k["lead_time_h_mean"],
                          u_pick=k["util_picker"], km=k["walked_km_total"]))

    data = dict(
        sc=dict(days=base.workload.days, orders=base.workload.orders, skus=base.workload.skus,
                slots=int(lay.n_slots), seed=base.seed, runtime=round(time.time() - t, 1),
                events=int(len(ev))),
        K={k: (None if (isinstance(v, float) and np.isnan(v)) else v) for k, v in K.items()},
        workers=[dict(id=i, role=r.role, util=float(r.utilization), km=float(r.walked_km), tasks=int(r.tasks))
                 for i, r in wt.iterrows()],
        hist=[int(x) for x in hist], q=qd, rows=rows, staff=staff, wids=wids,
        nodes=nodes, edges=edges_xy, n_storage=len(storage),
        frame_day=8, step=30,
    )
    (out / "frames.json").write_text("[\n" + ",\n".join(json.dumps(f, separators=(",", ":")) for f in frames) + "\n]\n")
    html = (Path(__file__).parent / "report_template.html").read_text()
    (out / "index.html").write_text(html.replace("/*__DATA__*/null", json.dumps(data, separators=(",", ":"))))
    print("report written to", out, f"({len(frames)} frames, {time.time()-t:.0f}s)")


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else "reports/phase1")
