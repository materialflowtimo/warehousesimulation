from __future__ import annotations

import numpy as np

from .base import PutawayStrategy, register


class _Fit(PutawayStrategy):
    """Shared: candidates = slots with enough free volume; waste penalty prefers snug slots."""
    waste_weight = 15.0   # metres of "cost" for completely wasting a slot

    def _cands(self, sim, hu):
        sku, tier = hu["sku"], sim.tier_of(hu)
        enough = sim.inv.free >= hu["volume"] - 1e-9
        compatible = np.array([
            sim.inv.slot_accepts(slot, sku)
            for slot in range(len(enough))
        ])
        idx = np.flatnonzero(enough & compatible & sim.slot_ok(sku, tier))
        if idx.size == 0 and not hu.get("strict") and sim.area[sku] == "shelf":
            idx = np.flatnonzero(enough & compatible & sim.slot_ok(sku, "forward" if tier == "reserve" else "reserve"))
        if idx.size == 0:
            return idx, None
        free = sim.inv.free
        waste = (free[idx] - hu["volume"]) / sim.layout.slot_vol[idx]
        return idx, self.waste_weight * waste


@register("putaway", "random")
class RandomPutaway(_Fit):
    def choose(self, sim, hu):
        idx, _ = self._cands(sim, hu)
        if idx.size == 0:
            return None
        return int(sim.rng.get("putaway").choice(idx))


@register("putaway", "nearest")
class NearestPutaway(_Fit):
    """Closest slot to the source node (shortest putaway trips)."""
    def choose(self, sim, hu):
        idx, waste = self._cands(sim, hu)
        if idx.size == 0:
            return None
        d = sim.layout.D[hu["src"], sim.layout.slot_node[idx]] + waste
        return int(idx[np.argmin(d)])


@register("putaway", "abc")
class AbcPutaway(_Fit):
    """A-items close to packing, C-items far away, B-items near the source."""
    def __init__(self, c_weight: float = 0.5):
        self.c_weight = c_weight      # 0 = C-items just go nearest; >0 pushes them away from packing

    def choose(self, sim, hu):
        idx, waste = self._cands(sim, hu)
        if idx.size == 0:
            return None
        lay = sim.layout
        nodes = lay.slot_node[idx]
        cls = sim.abc[hu["sku"]]
        if cls == "A":
            cost = lay.D[lay.PACK, nodes]
        elif cls == "C":
            cost = lay.D[hu["src"], nodes] - lay.D[lay.PACK, nodes] * self.c_weight
        else:
            cost = lay.D[hu["src"], nodes]
        return int(idx[np.argmin(cost + waste)])


@register("putaway", "same_sku")
class SameSkuPutaway(_Fit):
    """Store next to existing stock of the same SKU (keeps pick faces compact); else nearest."""
    def choose(self, sim, hu):
        idx, waste = self._cands(sim, hu)
        if idx.size == 0:
            return None
        lay = sim.layout
        nodes = lay.slot_node[idx]
        have = list(sim.inv.sku_slots.get(hu["sku"], {}))
        if have:
            cost = lay.D[np.ix_(lay.slot_node[have], nodes)].min(axis=0)
        else:
            cost = lay.D[hu["src"], nodes]
        return int(idx[np.argmin(cost + waste)])


@register("putaway", "replay")
class ReplayPutaway(_Fit):
    """Re-play recorded putaway decisions (key -> layout node name) from a CSV; anything not
    recorded or not possible falls back to 'nearest'. Used for what-if against real behaviour."""
    def __init__(self, path: str):
        import pandas as pd
        df = pd.read_csv(path)
        self.target = dict(zip(df["key"].astype(str), df["node"]))
        self.fallback = NearestPutaway()

    def choose(self, sim, hu):
        hu["replay"] = True
        node = sim.layout.index.get(self.target.get(str(hu.get("key"))))
        if node is not None:
            idx, waste = self._cands(sim, hu)
            if idx.size:
                lay = sim.layout
                m = np.array([n == node or node in [x for x, _ in lay.bay_access.get(n, [])]
                              for n in lay.slot_node[idx]])           # a walkway node also matches its bays
                if m.any():
                    return int(idx[m][np.argmin(waste[m])])
        return self.fallback.choose(sim, hu)


@register("putaway", "full_turnover")
class FullTurnover(_Fit):
    """Rank every SKU individually by pick frequency. The fastest mover gets the slot closest to the
    packing area, the slowest one the farthest: the target distance is the SKU's rank percentile within
    the distance distribution of all fitting slots. `spread` < 1 keeps even the slowest movers closer.
    This class ranks with hindsight (whole workload); see FullTurnoverDynamic for the realistic one."""
    dynamic = False

    def __init__(self, spread: float = 1.0):
        self.spread = spread

    def choose(self, sim, hu):
        idx, waste = self._cands(sim, hu)
        if idx.size == 0:
            return None
        lay = sim.layout
        d = lay.D[lay.PACK, lay.slot_node[idx]]
        p = sim.turnover_pct(hu["sku"], self.dynamic) * self.spread
        target = np.quantile(d, p)
        return int(idx[np.argmin(np.abs(d - target) + waste)])


@register("putaway", "full_turnover_dynamic")
class FullTurnoverDynamic(FullTurnover):
    """Same, but the ranking only uses picks that already happened (refreshed hourly)."""
    dynamic = True
