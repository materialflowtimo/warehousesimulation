"""Data + figures for inspecting single orders, workers and hot spots."""
from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.express as px

from ..data.synthetic import DAY
from ..model.layout import Layout

ORIGIN = pd.Timestamp("2026-03-02")


def clock(sec: float) -> str:
    d, r = divmod(float(sec), DAY)
    return f"Tag {int(d)} {int(r // 3600):02d}:{int(r % 3600 // 60):02d}:{int(r % 60):02d}"


def order_events(ev: pd.DataFrame, order_id: str) -> pd.DataFrame:
    e = ev[(ev.order_id == order_id) & ~ev.event.isin(["move"])].copy()
    e["zeit"] = e.ts.map(clock)
    return e[["zeit", "event", "worker", "node", "sku", "qty", "slot", "info"]].reset_index(drop=True)


def order_steps(ev: pd.DataFrame, order_id: str) -> pd.DataFrame:
    """Waiting/working time per stage of one order (hours)."""
    e = ev[ev.order_id == order_id]
    t = {k: float(e[e.event == k].ts.min()) for k in ["order_arrived", "order_released", "picked_order", "packed", "shipped"]}
    st = [("Waiting for release", "order_arrived", "order_released"),
          ("Picking (including waiting)", "order_released", "picked_order"),
          ("Packing (including waiting)", "picked_order", "packed"),
          ("Waiting for shipment (cut-off)", "packed", "shipped")]
    if np.isnan(t["packed"]):                       # production order: picked into Gitterboxen and driven to production
        st = [("Waiting for release (including Gitterbox)", "order_arrived", "order_released"),
              ("Picking (including waiting)", "order_released", "picked_order"),
              ("Delivery to production (including waiting)", "picked_order", "shipped")]
    return pd.DataFrame([dict(Stage=n, Hours=(t[b] - t[a]) / 3600) for n, a, b in st if not np.isnan(t[a] + t[b])])


def worker_gantt(ev: pd.DataFrame, worker: str, day: int):
    s = ev[(ev.event == "task_start") & (ev.worker == worker)][["entity_id", "ts", "info"]]
    e = ev[(ev.event == "task_end") & (ev.worker == worker)][["entity_id", "ts"]].rename(columns={"ts": "te"})
    m = s.merge(e, on="entity_id")
    m = m[(m.ts >= day * DAY) & (m.ts < (day + 1) * DAY)]
    if m.empty:
        return None
    m["Start"] = ORIGIN + pd.to_timedelta(m.ts, unit="s")
    m["Ende"] = ORIGIN + pd.to_timedelta(m.te, unit="s")
    m["Aufgabe"] = m["info"]
    fig = px.timeline(m, x_start="Start", x_end="Ende", y=[worker] * len(m), color="Aufgabe",
                      color_discrete_map={"pick": "#257de0", "putaway": "#f47230", "pack": "#008a17",
                                          "return_check": "#6a4ce2", "replenish": "#f2a600",
                                          "pick_forklift": "#d93025", "pick_team": "#9334e6", "assist": "#c58af9",
                                          "depalletize": "#12b5cb", "unload": "#0b8043", "putaway_shelf": "#f29900",
                                          "deliver": "#a52714"})
    fig.update_yaxes(title="", visible=False)
    fig.update_layout(height=200, margin=dict(l=0, r=0, t=10, b=0))
    return fig


def pick_heatmap(ev: pd.DataFrame, lay: Layout):
    p = ev[ev.event == "picked"].node.value_counts()
    A, P = lay.walk_aisles, lay.cfg.positions
    z = np.zeros((P, A))
    for name, n in p.items():
        m = lay.meta[name]
        if m["aisle"] >= 0:
            z[m["pos"], m["aisle"]] = n
    fig = px.imshow(z, aspect="auto", color_continuous_scale="YlOrRd", labels=dict(x="Gang", y="Position", color="Picks"))
    fig.update_layout(height=420, margin=dict(l=0, r=0, t=10, b=0),
                      xaxis=dict(tickmode="array", tickvals=list(range(A)), ticktext=list(range(1, A + 1))))
    return fig


def aisle_wait_by_aisle(ev: pd.DataFrame, lay: Layout) -> pd.DataFrame:
    w = ev[ev.event == "aisle_wait"]
    a = w.node.map(lambda n: lay.meta[n]["aisle"] + 1)
    return w.groupby(a).duration.sum().div(3600).reindex(range(1, lay.walk_aisles + 1), fill_value=0).rename("Wartestunden").to_frame()
