"""Strategy interfaces + registry. Strategies get a read-only view of the simulation
(`sim`) and only return decisions; they never mutate state."""
from __future__ import annotations

REGISTRY: dict[str, dict[str, type]] = {
    "putaway": {}, "dispatching": {}, "release": {}, "routing": {}, "replenishment": {}, "storage": {},
}


def register(category: str, name: str):
    def deco(cls):
        REGISTRY[category][name] = cls
        cls.name = name
        return cls
    return deco


def make(category: str, spec) -> object:
    """spec: 'name' or {'name': ..., **params}"""
    if isinstance(spec, str):
        name, params = spec, {}
    else:
        spec = dict(spec)
        name = spec.pop("name")
        params = spec
    try:
        return REGISTRY[category][name](**params)
    except KeyError:
        raise ValueError(f"unknown {category} strategy '{name}', have {sorted(REGISTRY[category])}")


class PutawayStrategy:
    def choose(self, sim, hu: dict):  # -> slot index | None
        raise NotImplementedError


class DispatchingRule:
    def select(self, sim, worker, tasks: list):  # -> task
        raise NotImplementedError


class ReleaseScheduler:
    def on_arrival(self, sim, order: dict) -> None:
        raise NotImplementedError

    def process(self, sim):  # optional SimPy generator
        return None


class ReplenishmentPolicy:
    on_pick = True       # check after every pick of the article (False: only by the periodic scan)
    interval_min = 0.0   # > 0: additionally scan all articles with reserve stock every x minutes

    def quantity(self, sim, sku) -> int:   # units to move reserve -> forward now (0 = nothing)
        raise NotImplementedError


class StoragePolicy:
    """Pallet-rack warehouse: does a delivered article go to the Shelf (depalletized, small compartments) or
    stay on its pallet and go to the pallet rack?"""
    def choose(self, sim, sku: str, qty: int, volume: float, seeding: bool = False) -> str:   # "shelf" | "rack"
        raise NotImplementedError

    def split(self, sim, sku: str, qty: int, volume: float) -> tuple[int, int]:
        """(units depalletized to the Shelf, units that stay on the pallet for the rack); default: all or nothing."""
        return (qty, 0) if self.choose(sim, sku, qty, volume) == "shelf" else (0, qty)


class PickRouting:
    def order(self, sim, start: int, stops: list):  # stops: [(slot, sku, qty)] -> reordered
        raise NotImplementedError
