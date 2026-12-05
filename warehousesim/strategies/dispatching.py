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
