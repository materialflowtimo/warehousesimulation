"""Synthetic workload generator. Produces the same tables a real-data importer must
produce (see Workload), so real data can later replace it 1:1."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict

DAY = 86400.0


class SyntheticConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")   # typos in YAML must fail loudly
    days: int = 30
    orders: int = 10_000
    skus: int = 2000
    open_hour: float = 6.0
    close_hour: float = 20.0
    cutoff_hour: float = 16.0          # carrier departure
    order_before_cutoff_h: float = 3.0  # orders arriving later ship next day
    return_rate: float = 0.06           # share of order lines returned
    initial_cover_days: float = 12.0
    max_hu_volume: float = 1500.0       # litres, largest handling unit (pallet)
    oversize_share: float = 0.03        # share of SKUs that are oversize (long/bulky, own storage area)
    racking_share: float = 0.12         # share of SKUs delivered on pallets that are NOT depalletized (-> Racking)
    production_share: float = 0.15      # share of orders that are internal production orders (Gitterbox)
    production_lead_h: float = 8.0      # production orders are due this long after arrival
    production_qty_mean: float = 4.0    # production orders ask for more units per line


@dataclass
class Workload:
    """skus: sku, unit_volume, abc, hazmat, length_cm, width_cm, height_cm, oversize, weight_kg, racking |
    initial_stock: sku, qty |
    deliveries: delivery_id, ts, sku, qty (one row = one handling unit) |
    orders: order_id, ts, due_ts, sku, qty, kind (customer|production; one row = one line) |
    returns: return_id, ts, sku, qty"""
    skus: pd.DataFrame
    initial_stock: pd.DataFrame
    deliveries: pd.DataFrame
    orders: pd.DataFrame
    returns: pd.DataFrame
    horizon: float


def apply_surge(wl: Workload, day: int, factor: float, seed: int = 1) -> Workload:
    """Extra orders on one day: clones of that day's orders, jittered in time (demand peak)."""
    if factor <= 1.0 or day < 0:
        return wl
    rng = np.random.default_rng(seed + 13)
    o = wl.orders
    today = o[(o.ts >= day * DAY) & (o.ts < (day + 1) * DAY)]
    ids = today.order_id.unique()
    n_extra = int(round(len(ids) * (factor - 1)))
    if n_extra == 0:
        return wl
    pick = rng.choice(ids, n_extra, replace=True)
    parts = []
    for k, oid in enumerate(pick):
        g = today[today.order_id == oid].copy()
        g["order_id"] = f"{oid}x{k}"
        g["ts"] = np.clip(g.ts.iloc[0] + rng.uniform(-2, 2) * 3600, day * DAY + 6 * 3600, day * DAY + 20 * 3600)
        parts.append(g)
    orders = pd.concat([o] + parts).sort_values(["ts", "order_id"], kind="stable").reset_index(drop=True)
    return Workload(wl.skus, wl.initial_stock, wl.deliveries, orders, wl.returns, wl.horizon)


def generate(cfg: SyntheticConfig, seed: int = 1) -> Workload:
    rng = np.random.default_rng(seed)
    n = cfg.skus
    uv0 = np.clip(rng.lognormal(np.log(6.0), 1.0, n), 0.3, 300.0)
    side = np.cbrt(uv0 * 1000)                                   # cm of an equivalent cube
    a, b = np.exp(rng.normal(0, 0.3, n)), np.exp(rng.normal(0, 0.3, n))
    dl, dw = np.minimum(side * a, 115), np.minimum(side * b, 75)
    dh = np.minimum(uv0 * 1000 / (dl * dw), 150)
    oversize = rng.random(n) < cfg.oversize_share
    k = int(oversize.sum())
    dl[oversize], dw[oversize], dh[oversize] = rng.uniform(160, 300, k), rng.uniform(60, 150, k), rng.uniform(40, 120, k)
    uv = (dl * dw * dh / 1000).round(2)                          # volume consistent with dimensions
    racking = (rng.random(n) < cfg.racking_share) & ~oversize    # pallet goods: stay on the pallet in the Racking
    dens = np.exp(rng.normal(np.log(0.3), 0.8, n))               # kg per litre
    weight = np.clip(uv * dens, 0.05, 60.0).round(2)             # kg per unit
    weight[racking] = np.clip(weight[racking], 5, 60)
    pop = 1.0 / np.arange(1, n + 1) ** 0.8
    rng.shuffle(pop)
    pop /= pop.sum()
    sku_ids = np.array([f"SKU{i:05d}" for i in range(n)])

    # order arrivals: weekday weights, daytime
    day_w = np.array([1, 1, 1, 1, 1, 0.4, 0.0])
    weights = np.array([day_w[d % 7] for d in range(cfg.days)])
    weights /= weights.sum()
    days = rng.choice(cfg.days, cfg.orders, p=weights)
    hours = rng.uniform(cfg.open_hour, cfg.close_hour, cfg.orders)
    ts = np.sort(days * DAY + hours * 3600)
    production = rng.random(cfg.orders) < cfg.production_share
    cutoff = cfg.cutoff_hour * 3600
    day_of = np.floor(ts / DAY)
    tod = ts - day_of * DAY
    due = np.where(tod <= cutoff - cfg.order_before_cutoff_h * 3600,
                   day_of * DAY + cutoff, (day_of + 1) * DAY + cutoff)
    due = np.where(production, ts + cfg.production_lead_h * 3600, due)

    rows = []
    for i in range(cfg.orders):
        k = int(min(8, 1 + rng.poisson(1.5)))
        kind = "production" if production[i] else "customer"
        picks = rng.choice(n, k, replace=False, p=pop)
        for s in picks:
            q = int(1 + rng.poisson(cfg.production_qty_mean if production[i] else 1.2))
            q = max(1, min(q, int(cfg.max_hu_volume // uv[s])))
            rows.append((f"O{i:06d}", ts[i], due[i], sku_ids[s], q, kind))
    orders = pd.DataFrame(rows, columns=["order_id", "ts", "due_ts", "sku", "qty", "kind"])

    demand = orders.groupby("sku").qty.sum().reindex(sku_ids).fillna(0)
    per_day = demand / cfg.days
    rank = demand.rank(ascending=False, method="first")
    abc = np.where(rank <= 0.2 * n, "A", np.where(rank <= 0.5 * n, "B", "C"))
    skus = pd.DataFrame({"sku": sku_ids, "unit_volume": uv, "abc": abc,
                         "hazmat": (np.random.default_rng(seed + 7).random(n) < 0.03) & ~oversize & ~racking & (uv < 60),
                         "length_cm": dl.round(1), "width_cm": dw.round(1), "height_cm": dh.round(1),
                         "oversize": oversize, "weight_kg": weight, "racking": racking})

    init = np.ceil(per_day * cfg.initial_cover_days).astype(int)
    init[demand.values == 0] = 0
    initial_stock = pd.DataFrame({"sku": sku_ids, "qty": init.values})
    initial_stock = initial_stock[initial_stock.qty > 0].reset_index(drop=True)

    # inbound: weekly replenishment per sku, chunked into handling units, weekdays 06-14
    drows, did = [], 0
    uvmap = dict(zip(sku_ids, uv))
    delivered: dict[str, int] = {}
    for w in range(int(np.ceil(cfg.days / 7))):
        lo, hi = w * 7, min(cfg.days, (w + 1) * 7)
        cum = orders[orders.ts < (hi + 7) * DAY].groupby("sku").qty.sum()   # buy one week ahead (safety)
        n_deliv = 6
        arr = [(lo + rng.integers(0, 5)) * DAY + rng.uniform(6, 14) * 3600 for _ in range(n_deliv)]
        arr = [t for t in arr if t < cfg.days * DAY]
        for sku, c in cum.items():
            q = int(np.ceil(c * 1.02)) - delivered.get(sku, 0)           # keep total inbound ~ total demand
            if q <= 0:
                continue
            delivered[sku] = delivered.get(sku, 0) + q
            max_q = max(1, int(cfg.max_hu_volume // uvmap[sku]))
            d = int(rng.integers(0, len(arr)))
            while q > 0:
                c_ = min(q, max_q)
                drows.append((f"D{w:02d}{d:02d}", arr[d] + 0.0, sku, c_))
                q -= c_
    deliveries = pd.DataFrame(drows, columns=["delivery_id", "ts", "sku", "qty"]).sort_values("ts")
    deliveries = deliveries.reset_index(drop=True)

    # returns: some lines come back 2-10 days later
    ret = orders[rng.random(len(orders)) < cfg.return_rate].copy()
    ret["ts"] = ret.ts + rng.uniform(2, 10, len(ret)) * DAY
    ret = ret[ret.ts < cfg.days * DAY].sort_values("ts")
    ret = ret[["ts", "sku", "qty"]].reset_index(drop=True)
    ret.insert(0, "return_id", [f"R{i:05d}" for i in range(len(ret))])
    return Workload(skus, initial_stock, deliveries, orders, ret, cfg.days * DAY)
