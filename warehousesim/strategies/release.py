from __future__ import annotations

from .base import ReleaseScheduler, register


@register("release", "immediate")
class Immediate(ReleaseScheduler):
    def on_arrival(self, sim, order):
        sim.release_order(order)


@register("release", "wave")
class Wave(ReleaseScheduler):
    """Collect orders and release them together every `interval_min` minutes."""
    def __init__(self, interval_min: float = 60.0):
        self.interval = interval_min * 60.0
        self.pending: list[dict] = []

    def on_arrival(self, sim, order):
        self.pending.append(order)

    def process(self, sim):
        while True:
            yield sim.env.timeout(self.interval)
            batch, self.pending = self.pending, []
            for o in batch:
                sim.release_order(o)
