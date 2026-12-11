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
        cap = max(1, int(sim.sc.shelf_chunk_volume // sim.uv[sku]))
        if sim.has_pallets:                          # pallet rack: only as much as the free Shelf place takes
            cap = _chunk_units(sim, sku)
            if cap <= 0:
                return 0
        want = min(cap, max(1, math.ceil(self.target_days * dd)) - fwd)
        return max(0, min(res, want))


def _chunk_units(sim, sku) -> int:
    """Units that fit into the biggest Shelf place the article may use now (own place with room, or an empty one),
    at most one shelf chunk; 0 = no place free (nothing to replenish into)."""
    inv = sim.inv
    ok = inv.compatible_mask(sku) & sim.slot_ok(sku, "forward")
    free = float(inv.free[ok].max()) if ok.any() else 0.0
    return int(min(free, sim.chunk_volume) // sim.uv[sku])


@register("replenishment", "on_empty")
class OnEmpty(ReplenishmentPolicy):
    """Refill a full Shelf chunk as soon as the Shelf holds none of the article any more."""
    def quantity(self, sim, sku):
        if sim.inv.available(sku, False) > 0:
            return 0
        return _chunk_units(sim, sku)          # 0 when no Shelf place is free


@register("replenishment", "min_fill")
class MinFill(ReplenishmentPolicy):
    """Refill up to a full chunk as soon as the Shelf stock of the article falls below `fraction` of a chunk."""
    def __init__(self, fraction: float = 0.25):
        self.fraction = fraction

    def quantity(self, sim, sku):
        cap, fwd = _chunk_units(sim, sku), sim.inv.available(sku, False)
        return max(0, cap - fwd) if cap and fwd < self.fraction * cap else 0


@register("replenishment", "random")
class RandomReplen(ReplenishmentPolicy):
    """After a pick, refill a full chunk with probability `prob` (as long as the Shelf is not full anyway)."""
    def __init__(self, prob: float = 0.3):
        self.prob = prob

    def quantity(self, sim, sku):
        cap, fwd = _chunk_units(sim, sku), sim.inv.available(sku, False)
        if not cap or fwd >= cap or sim.rng.get("replen").random() >= self.prob:
            return 0
        return cap - fwd


@register("replenishment", "abc_days")
class AbcDays(ReplenishmentPolicy):
    """Cover in days by turnover class: fast movers get a bigger buffer on the Shelf than slow ones."""
    def __init__(self, days: dict | None = None):
        self.days = {"A": 3.0, "B": 2.0, "C": 1.0, **(days or {})}

    def quantity(self, sim, sku):
        dd, fwd = sim.daily_demand.get(sku, 0.0), sim.inv.available(sku, False)
        target = self.days.get(sim.abc.get(sku, "C"), 1.0)
        if fwd > max(1, math.ceil(target * dd / 2)):
            return 0
        cap = _chunk_units(sim, sku)
        return max(0, min(cap, max(1, math.ceil(target * dd)) - fwd))


@register("replenishment", "scan")
class PeriodicScan(MinDays):
    """Like min_days, but not after every pick: every `interval_min` minutes ALL articles are checked (rounds,
    e.g. when the inbound people have time)."""
    on_pick = False

    def __init__(self, interval_min: float = 60.0, min_days: float = 1.0, target_days: float = 3.0):
        super().__init__(min_days, target_days)
        self.interval_min = interval_min
