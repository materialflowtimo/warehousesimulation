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


@register("release", "pick_list")
class PickList(ReleaseScheduler):
    """The list of waiting orders: how it is sorted, grouped into batches and when it is released to the pickers.

    * `batch_size`   orders picked together on ONE tour (1 = every order alone = first come, first served)
    * `batch_method` how a batch is filled: fcfs (next orders in list order) | aisle_overlap (orders that visit the
                     same aisles as the first one) | due_date (same as fcfs on a due-date sorted list) |
                     "external:package.module:function" (own/external batching algorithm, see external.py)
    * `batch_params` extra keyword arguments for an external batching function; for shared_location: {level: sku | slot |
                     node | aisle} = what two orders must have in common to be put together (default node = same shelf)
    * `sort`         order of the list: fcfs (arrival) | due_date (earliest due date first)
    * `max_wait_min` a not yet full batch is released exactly when its oldest order has waited this long (0 = never; one timer event, no polling)
    * `release_times` hours of the day (e.g. [8, 11, 14]); if given, the list is only released at these times
                     (everything waiting, in full batches plus the remainder); empty = continuous
    * `cart_volume`  max litres per batch (0 = no limit)"""
    METHODS = ("fcfs", "aisle_overlap", "shared_location", "due_date")
    LEVELS = ("sku", "slot", "node", "aisle")
    SORTS = ("fcfs", "due_date")

    def __init__(self, batch_size: int = 1, batch_method: str = "fcfs", sort: str = "fcfs",
                 max_wait_min: float = 30.0, release_times: list[float] | None = None, cart_volume: float = 0.0,
                 batch_params: dict | None = None):
        if int(batch_size) < 1:
            raise ValueError("batch_size must be at least 1")
        self.external = None
        if batch_method == "ware_ops":                       # batching heuristics of ware_ops_algos
            from .external import load_callable
            self.external = load_callable("warehousesim.integrations.ware_ops_batching:group")
        elif isinstance(batch_method, str) and batch_method.startswith("external:"):
            from .external import load_callable
            self.external = load_callable(batch_method[len("external:"):])
        elif batch_method not in self.METHODS:
            raise ValueError(f"batch_method must be one of {self.METHODS}, 'ware_ops' or "
                             "'external:package.module:function'")
        if sort not in self.SORTS:
            raise ValueError(f"sort must be one of {self.SORTS}")
        self.batch_params = dict(batch_params or {})
        self.level = str(self.batch_params.get("level", "node")) if batch_method == "shared_location" else "aisle"
        if self.level not in self.LEVELS:
            raise ValueError(f"shared_location level must be one of {self.LEVELS}")
        self.batch_size, self.batch_method, self.sort = int(batch_size), batch_method, sort
        self.max_wait = float(max_wait_min) * 60.0
        self.release_times = sorted(float(h) for h in (release_times or []))
        self.cart_volume = float(cart_volume)
        self.pending: list[tuple[float, dict]] = []          # (arrival time, order) in arrival order
        self._armed: float | None = None                     # time of the pending max-wait timer (one at a time)

    def on_arrival(self, sim, order):
        self.pending.append((sim.env.now, order))
        if not self.release_times:
            self._release(sim, flush=False)
            self._arm(sim)

    def process(self, sim):
        return self._scheduled(sim) if self.release_times else None

    def _scheduled(self, sim):
        day = 0
        while day * 86400.0 <= sim.t_end:
            for h in self.release_times:
                t = day * 86400.0 + h * 3600.0
                if t > sim.env.now:
                    yield sim.env.timeout(t - sim.env.now)
                    self._release(sim, flush=True)
            day += 1

    def _arm(self, sim):
        """Event-driven max-wait: ONE timer at the exact moment the oldest waiting order reaches `max_wait`
        (no polling). When it fires the list is released and the timer is armed for the next deadline."""
        if self.batch_size <= 1 or self.max_wait <= 0 or self.release_times or not self.pending:
            return
        now = sim.env.now
        due = [ts + self.max_wait for ts, _ in self.pending if ts + self.max_wait > now + 1e-9]
        if not due:
            return
        t = min(due)
        if self._armed is not None and self._armed > now and self._armed <= t:
            return                                            # an earlier-or-equal timer is already running
        self._armed = t
        sim.env.process(self._deadline(sim, t))

    def _deadline(self, sim, t):
        yield sim.env.timeout(max(0.0, t - sim.env.now))
        if self._armed == t:
            self._armed = None
        self._release(sim, flush=False)
        self._arm(sim)

    def _group(self, sim, left):
        """Next batch from the (sorted) list `left` of (ts, order); returns (items, full)."""
        first = left[0]
        group, vol = [first], sim.order_volume(first[1])
        similar = self.batch_method in ("aisle_overlap", "shared_location")
        keys = (lambda o: sim.order_keys(o, self.level))              # noqa: E731
        aisles = set(keys(first[1])) if similar else set()
        rest = list(left[1:])
        full = self.batch_size == 1
        while rest and len(group) < self.batch_size:
            if similar:
                def score(it):
                    a = keys(it[1])
                    return len(a & aisles) / max(1, len(a | aisles))
                nxt = max(rest, key=score)
            else:
                nxt = rest[0]
            v = sim.order_volume(nxt[1])
            fits = getattr(sim, "batch_fits", None)
            if (self.cart_volume > 0 and vol + v > self.cart_volume) or (
                    fits is not None and not fits([x[1] for x in group] + [nxt[1]])):
                full = True                                   # cart / bin / trolley is full before the batch size
                break
            rest.remove(nxt)
            group.append(nxt)
            vol += v
            if similar:
                aisles |= set(keys(nxt[1]))
        return group, full or len(group) >= self.batch_size

    def _release_external(self, sim, flush: bool):
        """Hand the waiting list to the external batching function; orders it does not place stay on the list."""
        now = sim.env.now
        items = list(self.pending)
        if self.sort == "due_date":
            items.sort(key=lambda it: it[1]["due"])
        waited = self.max_wait > 0 and now - min(ts for ts, _ in items) >= self.max_wait - 1e-6
        if not (flush or waited or len(items) >= self.batch_size):
            return
        by_id = {it[1]["id"]: it for it in items}
        groups = self.external(sim, [o for _, o in items], self.batch_size, **self.batch_params)
        if not (flush or waited):                              # a partial batch only leaves after max_wait / flush
            groups = [g for g in groups if len(g) >= self.batch_size]
        used: set = set()
        for group in groups:
            ids = list(group)
            if not ids or any(i not in by_id or i in used for i in ids):
                raise ValueError("external batching must return groups of distinct, waiting order ids")
            used.update(ids)
        self.pending = [it for it in self.pending if it[1]["id"] not in used]
        fits = getattr(sim, "batch_fits", None)
        for group in groups:
            cur: list = []
            for i in group:                                   # split a group that does not fit on one tour
                o = by_id[i][1]
                if cur and fits is not None and not fits([x for x in cur] + [o]):
                    sim.release_batch(cur)
                    cur = []
                cur.append(o)
            sim.release_batch(cur)

    def _release(self, sim, flush: bool):
        if not self.pending:
            return
        if self.external is not None:
            return self._release_external(sim, flush)
        now = sim.env.now
        left = list(self.pending)
        if self.sort == "due_date" or self.batch_method == "due_date":
            left.sort(key=lambda it: it[1]["due"])
        out = []
        while left:
            group, full = self._group(sim, left)
            waited = self.max_wait > 0 and now - min(ts for ts, _ in group) >= self.max_wait - 1e-6
            if not (flush or full or waited):
                break
            ids = {id(it) for it in group}
            left = [it for it in left if id(it) not in ids]
            out.append(group)
        if not out:
            return
        done = {id(it) for g in out for it in g}
        self.pending = [it for it in self.pending if id(it) not in done]
        for group in out:
            sim.release_batch([o for _, o in group])
