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


@register("release", "batch")
class Batch(ReleaseScheduler):
    """Every `interval_min` minutes, group waiting orders into carts: seed = earliest due date,
    add orders that overlap most in aisles, until `max_orders` or `cart_volume` (litres) is hit."""
    def __init__(self, interval_min: float = 15.0, max_orders: int = 4, cart_volume: float = 600.0):
        self.interval, self.max_orders, self.cart_volume = interval_min * 60.0, max_orders, cart_volume
        self.pending: list[dict] = []

    def on_arrival(self, sim, order):
        self.pending.append(order)

    def process(self, sim):
        while True:
            yield sim.env.timeout(self.interval)
            left = sorted(self.pending, key=lambda o: o["due"])
            self.pending = []
            info = {o["id"]: (sim.order_aisles(o), sim.order_volume(o)) for o in left}
            while left:
                seed = left.pop(0)
                group, aisles, vol = [seed], set(info[seed["id"]][0]), info[seed["id"]][1]
                while left and len(group) < self.max_orders:
                    def score(o):
                        a = info[o["id"]][0]
                        return len(a & aisles) / max(1, len(a | aisles))
                    best = max(left, key=score)
                    if vol + info[best["id"]][1] > self.cart_volume:
                        break
                    left.remove(best)
                    group.append(best)
                    aisles |= info[best["id"]][0]
                    vol += info[best["id"]][1]
                sim.release_batch(group)
