"""KPIs are pure functions over the event log (same code for simulated and real data)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def order_table(ev: pd.DataFrame) -> pd.DataFrame:
    o = ev[ev.order_id.notna()]
    first = lambda name: o[o.event == name].groupby("order_id").ts.min()  # noqa: E731
    t = pd.DataFrame({"arrived": first("order_arrived"), "released": first("order_released"),
                      "packed": first("packed"), "shipped": first("shipped")})
    kind = o[o.event == "order_arrived"].set_index("order_id")["info"].str.extract(r"kind=(\w+)")[0]
    t["kind"] = kind.reindex(t.index).fillna("customer")
    ship = o[o.event == "shipped"].set_index("order_id")["info"]
    t["on_time"] = ship.eq("on_time").reindex(t.index)
    t["lead_h"] = (t.shipped - t.arrived) / 3600
    t["pick_pack_h"] = (t.packed - t.arrived) / 3600
    return t


def worker_table(ev: pd.DataFrame, horizon: float) -> pd.DataFrame:
    te = ev[ev.event == "task_end"]
    mv = ev[ev.event == "move"]
    busy = te.groupby("worker").duration.sum()
    dist = mv.assign(m=mv["info"].str.rstrip("m").astype(float)).groupby("worker").m.sum()
    tasks = te.groupby("worker").size()
    out = pd.DataFrame({"busy_h": busy / 3600, "walked_km": dist / 1000, "tasks": tasks}).fillna(0)
    avail = ev[ev.event == "worker_defined"].set_index("worker").duration
    out["utilization"] = busy / avail.reindex(out.index).fillna(horizon)
    out["role"] = [w.rstrip("0123456789") for w in out.index]
    return out


def kpis(ev: pd.DataFrame, horizon: float) -> dict:
    ot = order_table(ev)
    done = ot.dropna(subset=["shipped"])
    wt = worker_table(ev, horizon)
    picks = ev[ev.event == "picked"]
    k = {
        "orders_arrived": int(len(ot)),
        "orders_shipped": int(len(done)),
        "on_time_rate": float(done.on_time.astype(float).mean()) if len(done) else np.nan,
        "lead_time_h_mean": float(done.lead_h.mean()) if len(done) else np.nan,
        "lead_time_h_p95": float(done.lead_h.quantile(0.95)) if len(done) else np.nan,
        "pick_lines": int(len(picks)),
        "lines_short": int((ev.event == "line_short").sum()),
        "putaway_blocked": int((ev.event == "putaway_blocked").sum()),
        "walked_km_total": float(wt.walked_km.sum()),
        "aisle_wait_h_total": float(ev[ev.event == "aisle_wait"].duration.sum() / 3600),
        "pack_wait_h_total": float(ev[ev.event == "pack_wait"].duration.sum() / 3600),
        "forklift_picks": int(((ev.event == "task_end") & (ev["info"] == "pick_forklift")).sum()),
        "team_picks": int(((ev.event == "task_end") & (ev["info"] == "pick_team")).sum()),
        "depalletized": int((ev.event == "depalletized").sum()),
        "trucks_arrived": int((ev.event == "truck_arrived").sum()),
        "trucks_unloaded": int((ev.event == "truck_departed").sum()),
        "truck_gate_wait_min_mean": float(ev[ev.event == "truck_docked"].duration.mean() / 60) if (ev.event == "truck_docked").any() else np.nan,
        "truck_dwell_min_mean": float(ev[ev.event == "truck_departed"].duration.mean() / 60) if (ev.event == "truck_departed").any() else np.nan,
        "inbound_full_h_total": float(ev[ev.event == "inbound_full"].duration.sum() / 3600),
        "gb_wait_orders": int((ev.event == "gb_wait").sum()),
        "replenishments": int((ev.event == "replenished").sum()),
        "replenish_blocked": int((ev.event == "replenish_blocked").sum()),
    }
    for kind, g in done.groupby("kind"):
        k[f"orders_{kind}"] = int(len(g))
        k[f"on_time_rate_{kind}"] = float(g.on_time.astype(float).mean())
        k[f"lead_time_h_mean_{kind}"] = float(g.lead_h.mean())
    for role, g in wt.groupby("role"):
        k[f"util_{role}"] = float(g.utilization.mean())
        k[f"walked_km_{role}"] = float(g.walked_km.sum())
    ts = ev[(ev.event == "task_start") & (ev["info"] == "putaway")]
    k["putaway_wait_min_mean"] = float(ts.duration.mean() / 60) if len(ts) else np.nan
    return k


def queue_series(ev: pd.DataFrame, freq_s: float = 3600.0) -> pd.DataFrame:
    """Open tasks per kind over time (created minus started)."""
    c = ev[ev.event == "task_created"][["ts", "info"]].assign(d=1)
    s = ev[ev.event == "task_start"][["ts", "info"]].assign(d=-1)
    x = pd.concat([c, s]).sort_values("ts")
    x["open"] = x.groupby("info").d.cumsum()
    x["bin"] = (x.ts // freq_s) * freq_s
    return x.groupby(["bin", "info"]).open.last().unstack().ffill().fillna(0)
