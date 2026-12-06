"""SimPy simulation engine: arrivals -> tasks -> dispatcher -> workers -> event log."""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import simpy

from ..core.eventlog import EventLog
from ..core.rng import RngStreams
from ..data.synthetic import DAY, Workload, apply_surge
from ..model.inventory import Inventory
from ..model.layout import Layout
from ..scenarios import Scenario
from ..strategies import make

INF = float("inf")


@dataclass
class Task:
    id: int
    kind: str                # pick | putaway | pack | return_check
    node: int                # where the work starts (used by nearest-dispatching)
    created: float
    due: float = INF
    payload: dict = field(default_factory=dict)


@dataclass
class Worker:
    id: str
    role: str
    skills: list[str]
    speed: float
    node: int
    shift: tuple[float, float] = (0.0, 24.0)
    busy: bool = False
    absent_day: int = -1
    aisle: int = -1
    token: object = None

    def on_shift(self, now: float) -> bool:
        h = (now % DAY) / 3600
        return self.shift[0] <= h < self.shift[1] and self.absent_day != int(now // DAY)


class Warehouse:
    def __init__(self, sc: Scenario, wl: Workload, layout: Layout | None = None):
        self.sc = sc
        self.wl = apply_surge(wl, sc.disruptions.surge_day, sc.disruptions.surge_factor, sc.seed)
        wl = self.wl
        self.layout = layout or Layout(sc.layout)
        self.env = simpy.Environment()
        self.log = EventLog()
        self.rng = RngStreams(sc.seed)
        self.abc = dict(zip(wl.skus.sku, wl.skus.abc))
        self.uv = dict(zip(wl.skus.sku, wl.skus.unit_volume))
        self.inv = Inventory(self.layout, self.uv)
        self.times = sc.times
        st = sc.strategies
        self.putaway = make("putaway", st.putaway)
        self.dispatching = make("dispatching", st.dispatching)
        self.release = make("release", st.release)
        self.routing = make("routing", st.routing)
        self.replen = make("replenishment", st.replenishment)
        lay = self.layout
        self.slot_reserve = lay.slot_reserve
        self._hz = {True: lay.slot_hazmat, False: ~lay.slot_hazmat}
        sk = wl.skus
        self.oversize = dict(zip(sk.sku, sk["oversize"] if "oversize" in sk else [False] * len(sk)))
        if {"length_cm", "width_cm", "height_cm"} <= set(sk.columns):
            dd = np.sort(sk[["length_cm", "width_cm", "height_cm"]].to_numpy(float), axis=1)[:, ::-1]
        else:                                          # no dimensions known: assume a cube of the right volume
            dd = np.repeat(np.cbrt(sk.unit_volume.to_numpy(float) * 1000)[:, None], 3, axis=1)
        self.udims = dict(zip(sk.sku, map(tuple, dd)))
        self._slot_dim_types = np.unique(lay.slot_dims, axis=0)
        self._mask_cache: dict = {}
        self.parts_left: dict[str, int] = {}
        self.hazmat = dict(zip(wl.skus.sku, wl.skus.hazmat))
        self.daily_demand = (wl.orders.groupby("sku").qty.sum() / max(1.0, wl.horizon / DAY)).to_dict()
        self.replen_pending: set[str] = set()
        # turnover ranking: static (hindsight, from the whole workload) and dynamic (from picks so far)
        freq = wl.orders.groupby("sku").size().reindex(wl.skus.sku).fillna(0)
        self.static_pct = self._percentiles(freq.to_dict())
        self.pick_lines: dict[str, int] = {}
        self._dyn_pct: dict[str, float] = {}
        self._dyn_t = -1e18
        self.pack_stations = simpy.Resource(self.env, sc.pack_stations)
        self.aisles = ([simpy.Resource(self.env, sc.aisle_capacity) for _ in range(sc.layout.aisles)]
                       if sc.aisle_capacity > 0 else None)

        self.docks = simpy.Resource(self.env, sc.docks)
        self.forklifts_free = sc.forklifts      # total - in use (broken ones are still counted here)
        self.forklifts_down = 0
        self.tasks: dict[str, list[Task]] = {k: [] for k in ("pick", "pick_oversize", "putaway", "replenish", "pack", "return_check")}
        self._ids = itertools.count(1)
        self._wake = self.env.event()
        self.staged: list[dict] = []
        self.workers: list[Worker] = []
        n_role: dict[str, int] = {}
        for g in sc.workers:
            for _ in range(g.count):
                n_role[g.role] = n_role.get(g.role, 0) + 1
                skills = list(g.skills)
                if "putaway" in skills:                  # forklift drivers also replenish and pick oversize
                    skills += [x for x in ("replenish", "pick_oversize") if x not in skills]
                self.workers.append(Worker(f"{g.role}{n_role[g.role]}", g.role, skills, g.speed,
                                           self.layout.index[g.start], tuple(g.shift)))
        self.t_end = wl.horizon + sc.drain_days * DAY

    # ------------------------------------------------------------------ helpers
    def emit(self, event, entity_type="", entity_id=None, **kw):
        self.log.emit(self.env.now, event, entity_type, entity_id, **kw)

    def _dur(self, mean: float, stream="handling") -> float:
        s = self.times.noise
        return float(mean * self.rng.get(stream).lognormal(-s * s / 2, s))

    def _wake_dispatcher(self):
        if not self._wake.triggered:
            self._wake.succeed()

    def add_task(self, kind, node, due=INF, **payload) -> Task:
        t = Task(next(self._ids), kind, node, self.env.now, due, payload)
        self.tasks[kind].append(t)
        self.emit("task_created", "task", t.id, node=self.layout.names[node],
                  order_id=payload.get("order_id"), info=kind)
        self._wake_dispatcher()
        return t

    @staticmethod
    def _percentiles(freq: dict[str, float]) -> dict[str, float]:
        """0.0 = fastest mover ... 1.0 = slowest; ties share the mean rank; zero-frequency SKUs get 1.0."""
        s = pd.Series(freq, dtype=float)
        pos = s[s > 0]
        if pos.empty:
            return {}
        pct = (pos.rank(ascending=False, method="average") - 1) / max(1, len(pos) - 1)
        out = pct.to_dict()
        out.update({k: 1.0 for k in s.index[s <= 0]})
        return out

    def turnover_pct(self, sku: str, dynamic: bool) -> float:
        if not dynamic:
            return self.static_pct.get(sku, 1.0)
        if self.env.now - self._dyn_t > 3600:
            self._dyn_pct, self._dyn_t = self._percentiles(self.pick_lines), self.env.now
        return self._dyn_pct.get(sku, 0.5)       # no pick history yet: middle

    def slot_ok(self, sku):
        """Slots this SKU may use: unit dimensions fit, hazmat/oversize zone rules (cached per rule combo)."""
        d = self.udims[sku]
        fits = tuple(bool(all(d[i] <= row[i] + 1e-9 for i in range(3))) for row in self._slot_dim_types)
        key = (bool(self.hazmat.get(sku, False)), bool(self.oversize.get(sku, False)), fits)
        m = self._mask_cache.get(key)
        if m is None:
            lay = self.layout
            row_fit = {tuple(r): f for r, f in zip(map(tuple, self._slot_dim_types), fits)}
            fit = np.array([row_fit[tuple(r)] for r in lay.slot_dims])
            m = fit & self._hz[key[0]] & (lay.slot_oversize == key[1])
            self._mask_cache[key] = m
        return m

    hazmat_ok = slot_ok          # backwards-compatible name

    def tier_of(self, hu) -> str:
        if self.oversize.get(hu["sku"]):
            return "reserve"
        return hu.get("tier") or ("forward" if hu["volume"] <= self.sc.layout.reserve_above else "reserve")

    def _leave(self, w: Worker):
        if w.token is not None:
            self.aisles[w.aisle].release(w.token)
            w.token = None
        w.aisle = -1

    def _goto(self, w: Worker, dst: int, speed: float):
        """Move to dst; entering a storage aisle needs one of its limited 'places' (congestion)."""
        a = int(self.layout.aisle_of[dst])
        if a != w.aisle:
            self._leave(w)
            if a >= 0:
                if self.aisles is not None:
                    t0 = self.env.now
                    req = self.aisles[a].request()
                    yield req
                    w.token = req
                    if self.env.now > t0:
                        self.emit("aisle_wait", "worker", w.id, worker=w.id, node=self.layout.names[dst],
                                  duration=self.env.now - t0)
                w.aisle = a
        yield from self._move(w, dst, speed)

    def _move(self, w: Worker, dst: int, speed: float):
        d = self.layout.dist(w.node, dst)
        if d > 0:
            dur = d / speed
            self.emit("move", "worker", w.id, worker=w.id, node=self.layout.names[w.node],
                      node_to=self.layout.names[dst], duration=dur, info=f"{d:.1f}m")
            yield self.env.timeout(dur)
            w.node = dst

    # ------------------------------------------------------------------ setup
    def seed_inventory(self):
        rng = self.rng.get("init")
        lay, fmax = self.layout, self.sc.layout.reserve_above
        for sku, qty in zip(self.wl.initial_stock.sku, self.wl.initial_stock.qty):
            uv = self.uv[sku]
            fwd = min(int(qty), max(1, int(fmax // uv)))
            parts, rem = [(fwd, "forward")], int(qty) - fwd
            maxq = max(1, int(self.sc.workload.max_hu_volume // uv))
            while rem > 0:
                q = min(rem, maxq)
                parts.append((q, "forward" if q * uv <= fmax else "reserve"))
                rem -= q
            for q, tier in parts:
                vol = q * uv
                ok = (self.inv.free >= vol) & self.hazmat_ok(sku)
                idx = np.flatnonzero(ok & (self.slot_reserve == (tier == "reserve")))
                if idx.size == 0:
                    idx = np.flatnonzero(ok)
                if idx.size == 0:
                    self.inv.overflow[sku] += q
                    continue
                slot = int(rng.choice(idx))
                self.inv.claim_space(slot, vol)
                self.inv.add(slot, sku, q)
                self.log.emit(0.0, "stock_init", "slot", slot, node=lay.names[lay.slot_node[slot]],
                              sku=sku, qty=q, slot=slot, volume=vol)

    def _arrival_events(self):
        ev = []
        o = self.wl.orders.groupby("order_id", sort=False).agg(
            ts=("ts", "first"), due=("due_ts", "first"), skus=("sku", list), qtys=("qty", list))
        for oid, ts, due, skus, qtys in zip(o.index, o.ts, o.due, o.skus, o.qtys):
            ev.append((float(ts), "order", dict(id=oid, ts=float(ts), due=float(due),
                                                lines=list(zip(skus, map(int, qtys))))))
        d = self.wl.deliveries.groupby("delivery_id", sort=False).agg(
            ts=("ts", "first"), skus=("sku", list), qtys=("qty", list))
        for did, ts, skus, qtys in zip(d.index, d.ts, d.skus, d.qtys):
            ev.append((float(ts), "delivery", dict(id=did, lines=list(zip(skus, map(int, qtys))))))
        for r in self.wl.returns.itertuples():
            ev.append((float(r.ts), "return", dict(id=r.return_id, sku=r.sku, qty=int(r.qty))))
        ev.sort(key=lambda e: e[0])
        return ev

    # ------------------------------------------------------------------ processes
    def _arrivals(self, events):
        for ts, kind, p in events:
            if ts > self.env.now:
                yield self.env.timeout(ts - self.env.now)
            getattr(self, f"_on_{kind}")(p)

    def _on_order(self, o):
        self.emit("order_arrived", "order", o["id"], order_id=o["id"], qty=len(o["lines"]),
                  info=f"due={o['due']:.0f}")
        self.release.on_arrival(self, o)

    def release_order(self, o):
        self.release_batch([o])

    def order_volume(self, o) -> float:
        return sum(q * self.uv[sku] for sku, q in o["lines"])

    def order_aisles(self, o) -> set[int]:
        """Aisles an order will (approximately) visit: nearest stocked slot per line. No reservation."""
        lay, out = self.layout, set()
        for sku, _ in o["lines"]:
            slots = self.inv.sku_slots.get(sku)
            if slots:
                s = min(slots, key=lambda x: (bool(lay.slot_reserve[x]), lay.D[lay.PACK, lay.slot_node[x]]))
                out.add(int(lay.aisle_of[lay.slot_node[s]]))
        return out

    def release_batch(self, orders):
        """Allocate stock; ONE pick task (cart) for the regular lines of a group of orders plus one
        forklift task per order for its oversize lines. The order goes to packing when all parts are done."""
        lay, stops, os_stops, live = self.layout, [], {}, []
        for o in orders:
            n0, reg, big = len(stops), [], []
            for sku, qty in o["lines"]:
                got = self.inv.allocate(sku, qty, lay.PACK)
                short = qty - sum(q for _, q in got)
                if short:
                    self.emit("line_short", "order", o["id"], order_id=o["id"], sku=sku, qty=short)
                for slot, q in got:
                    (big if lay.slot_oversize[slot] else reg).append((slot, sku, q, o["id"]))
                self._check_replen(sku)
            if not reg and not big:
                self.emit("order_cancelled", "order", o["id"], order_id=o["id"], info="no stock")
                continue
            self.emit("order_released", "order", o["id"], order_id=o["id"],
                      info=f"batch={len(orders)}" if len(orders) > 1 else None)
            stops += reg
            if big:
                os_stops[o["id"]] = big
            live.append(dict(id=o["id"], due=o["due"], n_lines=len(o["lines"]), n_os=len({b[1] for b in big}),
                             reg=bool(reg)))
            self.parts_left[o["id"]] = bool(reg) + bool(big)
        if stops:
            ords = [x for x in live if x["reg"]]
            self.add_task("pick", int(lay.slot_node[stops[0][0]]), due=min(x["due"] for x in ords),
                          order_id=ords[0]["id"], orders=ords, stops=stops)
        for x in live:
            if x["id"] in os_stops:
                b = os_stops[x["id"]]
                self.add_task("pick_oversize", int(lay.slot_node[b[0][0]]), due=x["due"], order_id=x["id"],
                              orders=[x], stops=b, needs_forklift=True)

    def _part_done(self, o):
        """One part (regular pick / oversize pick) of an order reached the packing area."""
        self.parts_left[o["id"]] -= 1
        if self.parts_left[o["id"]] == 0:
            self.emit("picked_order", "order", o["id"], order_id=o["id"])
            self.add_task("pack", self.layout.PACK, due=o["due"], order_id=o["id"], n_lines=o["n_lines"],
                          n_os=o["n_os"])

    def _check_replen(self, sku):
        if sku in self.replen_pending or self.oversize.get(sku):
            return
        qty = self.replen.quantity(self, sku)
        if qty <= 0:
            return
        lay = self.layout
        best = max(((q - self.inv.reserved[(s, sku)], s) for s, q in self.inv.sku_slots[sku].items()
                    if lay.slot_reserve[s]), default=(0, None))
        if best[1] is None or best[0] <= 0:
            return
        qty = min(qty, best[0])
        self.inv.reserved[(best[1], sku)] += qty
        self.replen_pending.add(sku)
        self.add_task("replenish", int(lay.slot_node[best[1]]), sku=sku, qty=qty, slot=best[1])

    def _on_delivery(self, d):
        self.emit("delivery_arrived", "delivery", d["id"], qty=len(d["lines"]))
        self.env.process(self._receive(d))

    def _receive(self, d):
        t0 = self.env.now
        with self.docks.request() as req:
            yield req
            self.emit("dock_assigned", "delivery", d["id"], duration=self.env.now - t0)
            for i, (sku, qty) in enumerate(d["lines"]):
                yield self.env.timeout(self._dur(self.times.unload_hu))
                vol = qty * self.uv[sku]
                self.add_putaway(sku, qty, vol, self.layout.IN, key=f"{d['id']}:{i}")

    def add_putaway(self, sku, qty, vol, src, key=None):
        self.add_task("putaway", src, sku=sku, qty=qty, volume=vol, src=src, key=key,
                      needs_forklift=vol > self.sc.pallet_volume)

    def _on_return(self, r):
        self.emit("return_arrived", "return", r["id"], sku=r["sku"], qty=r["qty"])
        self.add_task("return_check", self.layout.RET, sku=r["sku"], qty=r["qty"], return_id=r["id"])

    def _shipper(self):
        cutoff = self.sc.workload.cutoff_hour * 3600
        day = 0
        while day * DAY + cutoff <= self.t_end:
            t = day * DAY + cutoff
            if t > self.env.now:
                yield self.env.timeout(t - self.env.now)
            for o in self.staged:
                self.emit("shipped", "order", o["order_id"], order_id=o["order_id"],
                          info="on_time" if self.env.now <= o["due"] + 1e-6 else "late")
            self.staged = []
            day += 1

    def _shift_clock(self):
        """Wake the dispatcher at every shift boundary."""
        edges = sorted({h for w in self.workers for h in w.shift})
        day = 0
        while day * DAY <= self.t_end:
            for h in edges:
                t = day * DAY + h * 3600
                if t > self.env.now:
                    yield self.env.timeout(t - self.env.now)
                    self._wake_dispatcher()
            day += 1

    def _disruptions(self):
        d, rng = self.sc.disruptions, self.rng.get("disruptions")
        if d.absence_prob > 0:
            def absences():
                day = 0
                while day * DAY <= self.t_end:
                    for w in self.workers:
                        if rng.random() < d.absence_prob:
                            w.absent_day = day
                            self.log.emit(day * DAY, "worker_absent", "worker", w.id, worker=w.id)
                    yield self.env.timeout(DAY)
                    day += 1
            self.env.process(absences())
        if d.forklift_mtbf_h > 0:
            def breakdowns():
                while True:
                    yield self.env.timeout(float(rng.exponential(d.forklift_mtbf_h * 3600)))
                    self.forklifts_down = min(self.forklifts_down + 1, self.sc.forklifts)
                    self.emit("forklift_down", "equipment", None, info=f"down={self.forklifts_down}")
                    yield self.env.timeout(float(rng.exponential(d.forklift_mttr_h * 3600)))
                    self.forklifts_down = max(0, self.forklifts_down - 1)
                    self.emit("forklift_up", "equipment", None, info=f"down={self.forklifts_down}")
                    self._wake_dispatcher()
            self.env.process(breakdowns())

    def _dispatcher(self):
        while True:
            yield self._wake
            self._wake = self.env.event()
            self._assign()

    def _assign(self):
        for w in self.workers:
            if w.busy or not w.on_shift(self.env.now):
                continue
            elig = []
            for k in w.skills:
                for t in self.tasks[k]:
                    if t.payload.get("needs_forklift") and self.forklifts_free - self.forklifts_down <= 0:
                        continue
                    elig.append(t)
            if not elig:
                continue
            t = self.dispatching.select(self, w, elig)
            self.tasks[t.kind].remove(t)
            if t.payload.get("needs_forklift"):
                self.forklifts_free -= 1
                t.payload["forklift"] = True
            w.busy = True
            self.env.process(self._run(w, t))

    def _run(self, w: Worker, t: Task):
        t0 = self.env.now
        self.emit("task_start", "task", t.id, worker=w.id, order_id=t.payload.get("order_id"),
                  info=t.kind, duration=t0 - t.created)       # duration here = waiting time
        try:
            yield from getattr(self, f"_do_{t.kind}")(w, t)
        finally:
            self.emit("task_end", "task", t.id, worker=w.id, order_id=t.payload.get("order_id"),
                      info=t.kind, duration=self.env.now - t0)
            if t.payload.get("forklift"):
                self.forklifts_free += 1
            self._leave(w)
            w.busy = False
            self._wake_dispatcher()

    # ------------------------------------------------------------------ task bodies
    def _do_putaway(self, w, t):
        hu, lay = t.payload, self.layout
        speed = self.sc.forklift_speed if hu.get("forklift") else w.speed
        yield from self._goto(w, hu["src"], speed)
        yield self.env.timeout(self._dur(self.times.putaway_pickup))
        slot = self.putaway.choose(self, hu)
        if slot is None:
            self.inv.overflow[hu["sku"]] += hu["qty"]
            self.emit("putaway_blocked", "slot", None, worker=w.id, sku=hu["sku"], qty=hu["qty"],
                      volume=hu["volume"])
            return
        self.inv.claim_space(slot, hu["volume"])
        node = int(lay.slot_node[slot])
        yield from self._goto(w, node, speed)
        yield self.env.timeout(self._dur(self.times.putaway_store))
        self.inv.add(slot, hu["sku"], hu["qty"])
        self.emit("stored", "slot", slot, worker=w.id, node=lay.names[node], sku=hu["sku"],
                  qty=hu["qty"], slot=slot, volume=hu["volume"], info=hu.get("key"))

    def _do_pick(self, w, t):
        lay, tm = self.layout, self.times
        stops = self.routing.order(self, w.node, t.payload["stops"])
        for slot, sku, qty, oid in stops:
            node = int(lay.slot_node[slot])
            yield from self._goto(w, node, w.speed)
            yield self.env.timeout(self._dur(tm.pick_base + tm.pick_per_unit * qty))
            self.inv.remove(slot, sku, qty)
            self.pick_lines[sku] = self.pick_lines.get(sku, 0) + 1
            self.emit("picked", "order", oid, worker=w.id, node=lay.names[node],
                      order_id=oid, sku=sku, qty=qty, slot=slot,
                      volume=qty * self.uv[sku])
        yield from self._goto(w, lay.PACK, w.speed)
        yield self.env.timeout(self._dur(tm.pack_drop))
        for o in t.payload["orders"]:
            self._part_done(o)

    def _do_pick_oversize(self, w, t):
        lay, tm = self.layout, self.times
        speed = self.sc.forklift_speed if t.payload.get("forklift") else w.speed
        for slot, sku, qty, oid in self.routing.order(self, w.node, t.payload["stops"]):
            node = int(lay.slot_node[slot])
            yield from self._goto(w, node, speed)
            yield self.env.timeout(self._dur(tm.pick_oversize * qty + tm.pick_base))
            self.inv.remove(slot, sku, qty)
            self.pick_lines[sku] = self.pick_lines.get(sku, 0) + 1
            self.emit("picked", "order", oid, worker=w.id, node=lay.names[node], order_id=oid, sku=sku,
                      qty=qty, slot=slot, volume=qty * self.uv[sku], info="oversize")
        yield from self._goto(w, lay.PACK, speed)
        yield self.env.timeout(self._dur(tm.pack_drop))
        for o in t.payload["orders"]:
            self._part_done(o)

    def _do_pack(self, w, t):
        yield from self._goto(w, self.layout.PACK, w.speed)
        t0 = self.env.now
        with self.pack_stations.request() as req:
            yield req
            if self.env.now > t0:
                self.emit("pack_wait", "worker", w.id, worker=w.id, duration=self.env.now - t0)
            yield self.env.timeout(self._dur(self.times.pack_base + self.times.pack_per_line * t.payload["n_lines"]
                                           + self.times.pack_oversize * t.payload.get("n_os", 0)))
        oid = t.payload["order_id"]
        self.emit("packed", "order", oid, worker=w.id, order_id=oid)
        self.staged.append({"order_id": oid, "due": t.due})

    def _do_replenish(self, w, t):
        p, lay = t.payload, self.layout
        sku, qty, src = p["sku"], p["qty"], p["slot"]
        try:
            vol = qty * self.uv[sku]
            yield from self._goto(w, int(lay.slot_node[src]), w.speed)
            yield self.env.timeout(self._dur(self.times.putaway_pickup))
            self.inv.remove(src, sku, qty)
            self.emit("replen_out", "slot", src, worker=w.id, node=lay.names[int(lay.slot_node[src])], sku=sku,
                      qty=qty, slot=src, volume=vol)
            hu = dict(sku=sku, qty=qty, volume=vol, src=int(lay.slot_node[src]), tier="forward", strict=True)
            slot = self.putaway.choose(self, hu)
            if slot is None:                      # nowhere to go: put it back
                self.inv.claim_space(src, vol)
                self.inv.add(src, sku, qty)
                self.emit("replenish_blocked", "slot", src, worker=w.id, sku=sku, qty=qty)
                return
            self.inv.claim_space(slot, vol)
            node = int(lay.slot_node[slot])
            yield from self._goto(w, node, w.speed)
            yield self.env.timeout(self._dur(self.times.putaway_store))
            self.inv.add(slot, sku, qty)
            self.emit("replenished", "slot", slot, worker=w.id, node=lay.names[node], sku=sku, qty=qty,
                      slot=slot, volume=vol, info=f"from {src}")
        finally:
            self.replen_pending.discard(sku)

    def _do_return_check(self, w, t):
        p = t.payload
        yield from self._goto(w, self.layout.RET, w.speed)
        yield self.env.timeout(self._dur(self.times.return_inspect))
        if self.rng.get("returns").random() < self.sc.return_restock_prob:
            self.emit("return_restocked", "return", p["return_id"], worker=w.id, sku=p["sku"], qty=p["qty"])
            self.add_putaway(p["sku"], p["qty"], p["qty"] * self.uv[p["sku"]], self.layout.RET, key=p["return_id"])
        else:
            self.emit("return_disposed", "return", p["return_id"], worker=w.id, sku=p["sku"], qty=p["qty"])

    # ------------------------------------------------------------------ run
    def run(self):
        self.seed_inventory()
        self.env.process(self._dispatcher())
        self.env.process(self._shipper())
        self.env.process(self._shift_clock())
        self._disruptions()
        n_days = self.t_end / DAY
        for w in self.workers:   # self-describing log: available time per worker
            self.emit("worker_defined", "worker", w.id, worker=w.id, info=w.role,
                      duration=(w.shift[1] - w.shift[0]) * 3600 * n_days)
        proc = self.release.process(self)
        if proc is not None:
            self.env.process(proc)
        self.env.process(self._arrivals(self._arrival_events()))
        self.env.run(until=self.t_end)
        return self.log
