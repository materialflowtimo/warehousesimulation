"""Pallet-rack warehouse: does a delivered article go to the Shelf or onto the pallet rack?

"shelf" = depalletize and store in small compartments, "rack" = the pallet stays whole and goes to a rack place
(forklift). Only used when the layout has pallet rows (`layout.pallet_rows > 0`)."""
from __future__ import annotations


from .base import StoragePolicy, register


@register("storage", "shelf_only")
class ShelfOnly(StoragePolicy):
    """Everything goes to the Shelf (the rack stays empty)."""
    def choose(self, sim, sku, qty, volume, seeding=False):
        return "shelf"


@register("storage", "rack_only")
class RackOnly(StoragePolicy):
    """Everything stays on its pallet and goes to the rack; the Shelf is refilled from the rack (replenishment)."""
    def choose(self, sim, sku, qty, volume, seeding=False):
        return "rack"


@register("storage", "overflow")
class Overflow(StoragePolicy):
    """Shelf first; the delivery goes to the rack when the Shelf cannot take it. An article that already has Shelf
    places only counts those (`own_places_only`): is its place full, the pallet goes to the rack. An article without
    a Shelf place goes to the Shelf as long as any free compartment fits."""
    def __init__(self, own_places_only: bool = True):
        self.own_places_only = own_places_only

    def choose(self, sim, sku, qty, volume, seeding=False):
        need = min(volume, sim.chunk_volume)
        inv, lay = sim.inv, sim.layout
        own = [s for s in inv.sku_slots.get(sku, {}) if not lay.slot_reserve[s]]
        fs = sim.fixed_slot.get(sku)
        if fs is not None:
            own = [fs]
        if own and self.own_places_only:
            room = any(inv.free[s] >= need - 1e-9 for s in own)
            return "shelf" if room else "rack"
        ok = (inv.free >= need - 1e-9) & inv.compatible_mask(sku) & sim.slot_ok(sku, "forward")
        return "shelf" if ok.any() else "rack"


@register("storage", "cover")
class Cover(StoragePolicy):
    """Shelf while it holds less than `days` days of demand of the article; above that the pallet goes to the rack."""
    def __init__(self, days: float = 14.0):
        self.days = days

    def choose(self, sim, sku, qty, volume, seeding=False):
        dd = sim.daily_demand.get(sku, 0.0)
        have = sim.inv.available(sku, False) + sim.fwd_incoming.get(sku, 0)
        return "shelf" if have < self.days * dd else "rack"


@register("storage", "abc")
class Abc(StoragePolicy):
    """By turnover class: the classes in `rack_classes` (default C = slow movers) stay on the pallet in the rack."""
    def __init__(self, rack_classes: list[str] | None = None):
        self.rack_classes = set(rack_classes or ["C"])

    def choose(self, sim, sku, qty, volume, seeding=False):
        return "rack" if sim.abc.get(sku) in self.rack_classes else "shelf"


@register("storage", "share")
class Share(StoragePolicy):
    """A fixed share of the articles (the slowest movers) lives in the rack, the rest on the Shelf."""
    def __init__(self, share: float = 0.3):
        self.share = share
        self._rack: set | None = None

    def choose(self, sim, sku, qty, volume, seeding=False):
        if self._rack is None:
            order = sorted(sim.area, key=lambda k: sim.daily_demand.get(k, 0.0))      # slowest first
            self._rack = set(order[:int(round(self.share * len(order)))])
        return "rack" if sku in self._rack else "shelf"


@register("storage", "fixed")
class FixedLocations(StoragePolicy):
    """Articles with a fixed place stay on the Shelf; all other (chaotic) articles go to the rack."""
    def choose(self, sim, sku, qty, volume, seeding=False):
        return "shelf" if sim.putaway_mode.get(sku) == "fixed" else "rack"


@register("storage", "fixed_place")
class FixedPlace(StoragePolicy):
    """Standard "fixed place first": an article WITH a fixed place is depalletized and brought to that place; only when the
    place has no room for the delivery (counting what is already on its way) the pallet goes to the pallet rack. An article
    WITHOUT a fixed place goes straight to the pallet rack."""
    def choose(self, sim, sku, qty, volume, seeding=False):
        fs = sim.fixed_slot.get(sku)
        if fs is None:
            return "rack"
        free = float(sim.inv.free[fs]) - (0.0 if seeding else sim.fwd_incoming.get(sku, 0) * sim.uv[sku])
        return "shelf" if free >= volume - 1e-9 else "rack"


@register("storage", "fixed_place_split")
class FixedPlaceSplit(FixedPlace):
    """Like fixed_place, but a delivery that only partly fits into the fixed place is split: as much as fits is depalletized
    and brought to the place, the rest stays on the (partly emptied) pallet and goes to the pallet rack."""
    def split(self, sim, sku, qty, volume):
        fs = sim.fixed_slot.get(sku)
        if fs is None:
            return 0, qty
        free = float(sim.inv.free[fs]) - sim.fwd_incoming.get(sku, 0) * sim.uv[sku]
        fit = max(0, min(qty, int((free + 1e-9) // sim.uv[sku])))
        return fit, qty - fit


@register("storage", "pallet_size")
class PalletSize(StoragePolicy):
    """By delivery size: a delivery that fills at least `min_fill` of a pallet place stays on the pallet (rack),
    small deliveries are depalletized to the Shelf."""
    def __init__(self, min_fill: float = 0.5):
        self.min_fill = min_fill

    def choose(self, sim, sku, qty, volume, seeding=False):
        return "rack" if volume >= self.min_fill * sim.pallet_volume else "shelf"
