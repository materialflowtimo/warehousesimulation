from __future__ import annotations

from .base import DispatchingRule, register


@register("dispatching", "fifo")
class Fifo(DispatchingRule):
    def select(self, sim, worker, tasks):
        return min(tasks, key=lambda t: t.created)


@register("dispatching", "nearest")
class Nearest(DispatchingRule):
    """Closest task first, with a small age bonus so nothing starves."""
    def __init__(self, age_weight: float = 0.01):
        self.age_weight = age_weight

    def select(self, sim, worker, tasks):
        D, now = sim.layout.D, sim.env.now
        return min(tasks, key=lambda t: D[worker.node, t.node] - self.age_weight * (now - t.created))


@register("dispatching", "edd")
class EarliestDueDate(DispatchingRule):
    """Earliest due date first; tasks without due date by age."""
    def select(self, sim, worker, tasks):
        return min(tasks, key=lambda t: (t.due, t.created))


@register("dispatching", "downstream_first")
class DownstreamFirst(DispatchingRule):
    """Serve tasks closer to shipping first (pack > pick > return > putaway > replenish), then nearest.
    Keeps work-in-process low."""
    ORDER = {"deliver": 0, "pack": 0, "pick": 1, "pick_team": 1, "pick_forklift": 1, "return_check": 2,
             "depalletize": 3, "putaway_shelf": 3, "putaway": 3, "replenish": 4}

    def select(self, sim, worker, tasks):
        D = sim.layout.D
        return min(tasks, key=lambda t: (self.ORDER.get(t.kind, 9), D[worker.node, t.node]))


@register("dispatching", "zone")
class Zone(DispatchingRule):
    """Each worker is bound to one aisle band; prefers tasks in the own band (nearest first),
    helps out elsewhere only when the own band is empty."""
    def __init__(self, zones: int = 3):
        self.zones = zones

    def select(self, sim, worker, tasks):
        lay = sim.layout
        n = lay.walk_aisles
        mine = int("".join(c for c in worker.id if c.isdigit()) or 0) % self.zones

        def band(t):
            a = int(lay.aisle_of[t.node])
            return -1 if a < 0 else a * self.zones // n

        own = [t for t in tasks if band(t) in (mine, -1)]
        pool = own or tasks
        return min(pool, key=lambda t: lay.D[worker.node, t.node])
