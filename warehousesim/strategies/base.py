"""Strategy interfaces + registry. Strategies get a read-only view of the simulation
(`sim`) and only return decisions; they never mutate state."""
from __future__ import annotations

REGISTRY: dict[str, dict[str, type]] = {
    "putaway": {}, "dispatching": {}, "release": {}, "routing": {}, "replenishment": {},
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
    def quantity(self, sim, sku) -> int:   # units to move reserve -> forward now (0 = nothing)
        raise NotImplementedError


class PickRouting:
    def order(self, sim, start: int, stops: list):  # stops: [(slot, sku, qty)] -> reordered
        raise NotImplementedError
