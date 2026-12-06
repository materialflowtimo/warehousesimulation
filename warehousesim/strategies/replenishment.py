from __future__ import annotations

import math

from .base import ReplenishmentPolicy, register


@register("replenishment", "none")
class NoReplenishment(ReplenishmentPolicy):
    def quantity(self, sim, sku):
        return 0


@register("replenishment", "min_days")
class MinDays(ReplenishmentPolicy):
    """When forward stock covers less than `min_days` of demand, move up to `target_days`
    of demand (at least one unit, at most one forward slot) from the reserve."""
    def __init__(self, min_days: float = 1.0, target_days: float = 3.0):
        self.min_days, self.target_days = min_days, target_days

    def quantity(self, sim, sku):
        dd = sim.daily_demand.get(sku, 0.0)
        fwd = sim.inv.available(sku, False)
        if fwd > max(1, math.ceil(self.min_days * dd)):
            return 0
        res = sim.inv.available(sku, True)
        cap = max(1, int(sim.sc.layout.reserve_above // sim.uv[sku]))
        want = min(cap, max(1, math.ceil(self.target_days * dd)) - fwd)
        return max(0, min(res, want))
