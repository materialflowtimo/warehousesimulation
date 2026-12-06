from __future__ import annotations

import numpy as np

from .base import PutawayStrategy, register


class _Fit(PutawayStrategy):
    """Shared: candidates = slots with enough free volume; waste penalty prefers snug slots."""
    waste_weight = 15.0   # metres of "cost" for completely wasting a slot

    def _cands(self, sim, hu):
        ok = (sim.inv.free >= hu["volume"] - 1e-9) & sim.hazmat_ok(hu["sku"])
        idx = np.flatnonzero(ok & (sim.slot_reserve == (sim.tier_of(hu) == "reserve")))
        if idx.size == 0 and not hu.get("strict"):
            idx = np.flatnonzero(ok)          # other tier as fallback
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
            cost = -lay.D[lay.PACK, nodes] * 0.5
        else:
            cost = lay.D[hu["src"], nodes]
        return int(idx[np.argmin(cost + waste)])
