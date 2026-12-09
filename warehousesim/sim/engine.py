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
    kind: str                # pick | pick_team | pick_forklift | putaway | putaway_shelf | depalletize | replenish | pack | deliver | return_check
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
    mates: list = field(default_factory=list)     # team partners that walk along (heavy picks)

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
        self.weight = dict(zip(sk.sku, sk["weight_kg"] if "weight_kg" in sk else [0.0] * len(sk)))
        self.heavy = {k: v >= sc.heavy_kg for k, v in self.weight.items()}
        if {"length_cm", "width_cm", "height_cm"} <= set(sk.columns):
            dd = np.sort(sk[["length_cm", "width_cm", "height_cm"]].to_numpy(float), axis=1)[:, ::-1]
        else:                                          # no dimensions known: assume a cube of the right volume
            dd = np.repeat(np.cbrt(sk.unit_volume.to_numpy(float) * 1000)[:, None], 3, axis=1)
        self.udims = dict(zip(sk.sku, map(tuple, dd)))
        self._slot_dim_types = np.unique(lay.slot_dims, axis=0)
        shelf_dims = np.unique(lay.slot_dims[lay.slot_area == "shelf"], axis=0)
        flag = dict(zip(sk.sku, sk["racking"] if "racking" in sk else [False] * len(sk)))
        self.area: dict[str, str] = {}              # storage area per SKU: shelf | racking | oversize
        for sku in sk.sku:
            d = self.udims[sku]
            fits_shelf = bool(any(all(d[i] <= r[i] + 1e-9 for i in range(3)) for r in shelf_dims))
            self.area[sku] = ("oversize" if self.oversize[sku] else
                              "racking" if flag[sku] or not fits_shelf else "shelf")
        self.fwd_incoming: dict[str, int] = {}      # shelf units on their way (depalletized, not yet stored)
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
        self.aisles = ([simpy.Resource(self.env, sc.aisle_capacity) for _ in range(self.layout.walk_aisles)]
                       if sc.aisle_capacity > 0 else None)

        self.docks = simpy.Resource(self.env, sc.docks)
        self.forklifts_free = sc.forklifts      # total - in use (broken ones are still counted here)
        self.forklifts_down = 0
        self.trolleys_free = sc.trolleys
        self.gb_free = sc.gitterboxen
        self.gb_queue: list[dict] = []
        self.tasks: dict[str, list[Task]] = {k: [] for k in (
            "pick", "pick_team", "pick_forklift", "putaway", "putaway_shelf", "depalletize", "replenish",
            "pack", "deliver", "return_check")}
        self._ids = itertools.count(1)
        self._wake = self.env.event()
        self.staged: list[dict] = []
        self.workers: list[Worker] = []
        n_role: dict[str, int] = {}
        for g in sc.workers:
            for _ in range(g.count):
                n_role[g.role] = n_role.get(g.role, 0) + 1
                skills = list(g.skills)
                if "putaway" in skills:                  # forklift drivers also replenish, pick from Racking/oversize, deliver
                    skills += [x for x in ("replenish", "pick_forklift", "deliver") if x not in skills]
                if "pick" in skills and "pick_team" not in skills:    # pickers can team up for heavy parts
                    skills.append("pick_team")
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

    def slot_ok(self, sku, tier: str | None = None):
        """Slots this SKU may use in the given tier: right area, unit dimensions fit, hazmat rule on Shelves
        (cached per rule combo). Shelf SKUs: tier 'forward' = Shelf, 'reserve' = pallet in the Racking."""
        area = self.area[sku]
        if area == "shelf" and (tier or "forward") == "reserve" and not self.hazmat.get(sku, False):
            area = "racking"                           # (hazmat goods never stand in the normal Racking)
        d = self.udims[sku]
        fits = tuple(bool(all(d[i] <= row[i] + 1e-9 for i in range(3))) for row in self._slot_dim_types)
        hz = bool(self.hazmat.get(sku, False)) if area == "shelf" else None
        key = (area, hz, fits)
        m = self._mask_cache.get(key)
        if m is None:
            lay = self.layout
            row_fit = {tuple(r): f for r, f in zip(map(tuple, self._slot_dim_types), fits)}
            fit = np.array([row_fit[tuple(r)] for r in lay.slot_dims])
            m = fit & (lay.slot_area == area)
            if hz is not None:
                m = m & self._hz[hz]
            self._mask_cache[key] = m
        return m

    hazmat_ok = slot_ok          # backwards-compatible name

    def tier_of(self, hu) -> str:
        if self.area[hu["sku"]] != "shelf":
            return "reserve"
        return hu.get("tier") or "forward"

    def _leave(self, w: Worker):
        if w.token is not None:
            self.aisles[w.aisle].release(w.token)
            w.token = None
        w.aisle = -1

    def _goto(self, w: Worker, dst: int, speed: float):
        """Move through walk nodes; in plan mode, shelf nodes are graph leaves off the aisle path."""
        if dst in self.layout.bay_access:                # shelf bays are only reachable from walkway access nodes
            dst = self.layout.access_node(w.node, dst)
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
            for m in w.mates:                              # team partners walk along
                self.emit("move", "worker", m.id, worker=m.id, node=self.layout.names[m.node],
                          node_to=self.layout.names[dst], duration=dur, info=f"{d:.1f}m")
                m.node = dst
            yield self.env.timeout(dur)
            w.node = dst

    # ------------------------------------------------------------------ setup
    def seed_inventory(self):
        rng = self.rng.get("init")
        lay, fmax = self.layout, self.sc.shelf_chunk_volume
        for sku, qty in zip(self.wl.initial_stock.sku, self.wl.initial_stock.qty):
            uv = self.uv[sku]
            maxq = max(1, int(self.sc.workload.max_hu_volume // uv))
            if self.area[sku] == "shelf":              # a pick face on the Shelf, the rest as pallets in the Racking
                fwd = min(int(qty), max(1, int(fmax // uv)))
                parts, rem = [(fwd, "forward")], int(qty) - fwd
                if self.hazmat.get(sku):               # hazmat: everything in the hazmat shelves (in shelf-sized portions)
                    while rem > 0:
                        c = min(rem, max(1, int(fmax // uv)))
                        parts.append((c, "forward"))
                        rem -= c
            else:
                parts, rem = [], int(qty)
            while rem > 0:
                q = min(rem, maxq)
                parts.append((q, "reserve"))
                rem -= q
            for q, tier in parts:
                vol = q * uv
                compatible = self.inv.compatible_mask(sku)
                idx = np.flatnonzero((self.inv.free >= vol) & compatible & self.slot_ok(sku, tier))
                if idx.size == 0 and self.area[sku] == "shelf":
                    idx = np.flatnonzero((self.inv.free >= vol) & compatible & self.slot_ok(sku, "forward" if tier == "reserve" else "reserve"))
                if idx.size == 0:
                    self.inv.overflow[sku] += q
                    continue
                own = [i for i in idx if int(i) in self.inv.sku_slots.get(sku, {})]   # keep a SKU together
                slot = int(rng.choice(own if own else idx))
                self.inv.claim_space(slot, vol, sku)
                self.inv.add(slot, sku, q)
                self.log.emit(0.0, "stock_init", "slot", slot, node=lay.names[lay.slot_node[slot]],
                              sku=sku, qty=q, slot=slot, volume=vol)

    def _arrival_events(self):
        ev = []
        od = self.wl.orders if "kind" in self.wl.orders else self.wl.orders.assign(kind="customer")
        o = od.groupby("order_id", sort=False).agg(
            ts=("ts", "first"), due=("due_ts", "first"), kind=("kind", "first"), skus=("sku", list), qtys=("qty", list))
        for oid, ts, due, kind, skus, qtys in zip(o.index, o.ts, o.due, o.kind, o.skus, o.qtys):
            ev.append((float(ts), "order", dict(id=oid, ts=float(ts), due=float(due), kind=str(kind),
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
                  info=f"due={o['due']:.0f};kind={o.get('kind', 'customer')}")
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

    def _alloc_order(self, o, ref):
        """Reserve stock for an order and sort the picks by how they are done:
        reg = cart on Shelves, team = heavy Shelf parts (two people + trolley), big = Racking/oversize (forklift)."""
        lay, reg, team, big = self.layout, [], [], []
        for sku, qty in o["lines"]:
            got = self.inv.allocate(sku, qty, ref)
            short = qty - sum(q for _, q in got)
            if short:
                self.emit("line_short", "order", o["id"], order_id=o["id"], sku=sku, qty=short)
            for slot, q in got:
                st = (reg, team)[bool(self.heavy.get(sku))] if lay.slot_area[slot] == "shelf" else big
                st.append((slot, sku, q, o["id"]))
            self._check_replen(sku)
        return reg, team, big

    def release_batch(self, orders):
        """Allocate stock and create pick tasks. Customer orders: ONE cart task for the regular lines of a group
        of orders, plus per order a team task (heavy) and a forklift task (Racking/oversize); when all parts are
        at the packing area the order is packed. Production orders are collected in Gitterboxen on their own."""
        lay = self.layout
        cust = [o for o in orders if o.get("kind", "customer") != "production"]
        for o in orders:
            if o.get("kind") == "production":
                self._release_production(o)
        stops, parts, live = [], {}, []
        for o in cust:
            reg, team, big = self._alloc_order(o, lay.PACK)
            if not (reg or team or big):
                self.emit("order_cancelled", "order", o["id"], order_id=o["id"], info="no stock")
                continue
            self.emit("order_released", "order", o["id"], order_id=o["id"],
                      info=f"batch={len(cust)}" if len(cust) > 1 else None)
            stops += reg
            parts[o["id"]] = (team, big)
            live.append(self._live(o, reg, big))
            self.parts_left[o["id"]] = bool(reg) + bool(team) + bool(big)
        if stops:
            ords = [x for x in live if x["reg"]]
            self.add_task("pick", int(lay.slot_node[stops[0][0]]), due=min(x["due"] for x in ords),
                          order_id=ords[0]["id"], orders=ords, stops=stops, dest=lay.PACK)
        for x in live:
            self._part_tasks(x, *parts[x["id"]], dest=lay.PACK)

    def _live(self, o, reg, big):
        return dict(id=o["id"], due=o["due"], n_lines=len(o["lines"]), kind=o.get("kind", "customer"), reg=bool(reg),
                    n_os=len({b[1] for b in big if self.area[b[1]] == "oversize"}))

    def _part_tasks(self, x, team, big, dest):
        lay = self.layout
        if team:
            self.add_task("pick_team", int(lay.slot_node[team[0][0]]), due=x["due"], order_id=x["id"],
                          orders=[x], stops=team, dest=dest)
        if big:
            self.add_task("pick_forklift", int(lay.slot_node[big[0][0]]), due=x["due"], order_id=x["id"],
                          orders=[x], stops=big, dest=dest, needs_forklift=True)

    def _release_production(self, o):
        """Production orders need Gitterboxen; wait in a queue while none are free."""
        need = min(self.sc.gitterboxen, max(1, int(np.ceil(self.order_volume(o) / self.sc.gb_volume))))
        if self.gb_free < need or self.gb_queue:
            o["gb"] = need
            self.gb_queue.append(o)
            self.emit("gb_wait", "order", o["id"], order_id=o["id"], qty=need)
            return
        self._start_production(o, need)

    def _start_production(self, o, need):
        lay = self.layout
        self.gb_free -= need
        reg, team, big = self._alloc_order(o, lay.GB)
        if not (reg or team or big):
            self.gb_free += need
            self.emit("order_cancelled", "order", o["id"], order_id=o["id"], info="no stock")
            return
        self.emit("order_released", "order", o["id"], order_id=o["id"], info="production", qty=need)
        self.parts_left[o["id"]] = bool(reg) + bool(team) + bool(big)
        x = self._live(o, reg, big)
        x["gb"] = need
        if reg:
            self.add_task("pick", int(lay.slot_node[reg[0][0]]), due=o["due"], order_id=o["id"], orders=[x],
                          stops=reg, dest=lay.GB)
        self._part_tasks(x, team, big, dest=lay.GB)

    def _gb_release(self):
        while self.gb_queue:
            o = self.gb_queue[0]
            if self.gb_free < o["gb"]:
                break
            self.gb_queue.pop(0)
            self._start_production(o, o["gb"])

    def _part_done(self, o):
        """One part of an order reached its destination (packing area / Gitterbox staging)."""
        self.parts_left[o["id"]] -= 1
        if self.parts_left[o["id"]] == 0:
            self.emit("picked_order", "order", o["id"], order_id=o["id"])
            if o["kind"] == "production":
                self.add_task("deliver", self.layout.GB, due=o["due"], order_id=o["id"], boxes=o["gb"],
                              needs_forklift=True)
            else:
                self.add_task("pack", self.layout.PACK, due=o["due"], order_id=o["id"], n_lines=o["n_lines"],
                              n_os=o["n_os"])

    def _check_replen(self, sku):
        if sku in self.replen_pending or self.area[sku] != "shelf":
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
        self.add_task("replenish", int(lay.slot_node[best[1]]), sku=sku, qty=qty, slot=best[1], needs_forklift=True)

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

    def add_putaway(self, sku, qty, vol, src, key=None, returned=False):
        """Route a handling unit: Shelf SKUs are depalletized and carried to the Shelf in chunks (returns come
        loose and go straight to the Shelf); a pallet stays whole in the Racking when the Shelf is stocked well
        enough. Racking/oversize SKUs always go as pallet with a forklift."""
        if self.area[sku] == "shelf":
            if returned:
                return self._shelf_chunks(sku, qty, src, key)
            dd = self.daily_demand.get(sku, 0.0)
            have = self.inv.available(sku, False) + self.fwd_incoming.get(sku, 0)
            if self.hazmat.get(sku) or have < self.sc.forward_cover_days * dd:
                self.fwd_incoming[sku] = self.fwd_incoming.get(sku, 0) + qty
                return self.add_task("depalletize", src, sku=sku, qty=qty, volume=vol, src=src, key=key)
        self.add_task("putaway", src, sku=sku, qty=qty, volume=vol, src=src, key=key, tier="reserve",
                      needs_forklift=True)

    def _shelf_chunks(self, sku, qty, src, key, incoming=False):
        uv = self.uv[sku]
        cu = max(1, int(self.sc.shelf_chunk_volume // uv))
        j = 0
        while qty > 0:
            c = min(qty, cu)
            self.add_task("putaway_shelf", src, sku=sku, qty=c, volume=c * uv, src=src, tier="forward",
                          incoming=incoming, key=f"{key}.{j}" if key is not None else None)
            qty -= c
            j += 1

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

    def _helper_for(self, w: Worker):
        """Nearest idle picker on shift who can help `w` carry a heavy part."""
        D, now = self.layout.D, self.env.now
        c = [h for h in self.workers if h is not w and not h.busy and h.on_shift(now) and "pick" in h.skills]
        return min(c, key=lambda h: D[w.node, h.node]) if c else None

    def _assign(self):
        for w in self.workers:
            if w.busy or not w.on_shift(self.env.now):
                continue
            elig = []
            team_ok = None
            for k in w.skills:
                for t in self.tasks[k]:
                    if t.payload.get("needs_forklift") and self.forklifts_free - self.forklifts_down <= 0:
                        continue
                    if k == "pick_team":
                        if team_ok is None:
                            team_ok = self.trolleys_free > 0 and self._helper_for(w) is not None
                        if not team_ok:
                            continue
                    elig.append(t)
            if not elig:
                continue
            t = self.dispatching.select(self, w, elig)
            self.tasks[t.kind].remove(t)
            if t.payload.get("needs_forklift"):
                self.forklifts_free -= 1
                t.payload["forklift"] = True
            if t.kind == "pick_team":
                h = self._helper_for(w)
                self.trolleys_free -= 1
                h.busy = True
                t.payload["helper"] = h
            w.busy = True
            self.env.process(self._run(w, t))

    def _run(self, w: Worker, t: Task):
        t0 = self.env.now
        h = t.payload.get("helper")
        self.emit("task_start", "task", t.id, worker=w.id, order_id=t.payload.get("order_id"),
                  info=t.kind, duration=t0 - t.created)       # duration here = waiting time
        if h:
            self.emit("task_start", "task", t.id, worker=h.id, order_id=t.payload.get("order_id"), info="assist",
                      duration=0.0)
        try:
            yield from getattr(self, f"_do_{t.kind}")(w, t)
        finally:
            self.emit("task_end", "task", t.id, worker=w.id, order_id=t.payload.get("order_id"),
                      info=t.kind, duration=self.env.now - t0)
            if h:
                self.emit("task_end", "task", t.id, worker=h.id, order_id=t.payload.get("order_id"),
                          info="assist", duration=self.env.now - t0)
                w.mates = []
                h.busy = False
                self.trolleys_free += 1
            if t.payload.get("forklift"):
                self.forklifts_free += 1
            self._leave(w)
            w.busy = False
            self._wake_dispatcher()

    # ------------------------------------------------------------------ task bodies
    def _do_putaway(self, w, t):
        hu, lay, tm = t.payload, self.layout, self.times
        speed = self.sc.forklift_speed if hu.get("forklift") else w.speed
        yield from self._goto(w, hu["src"], speed)
        yield self.env.timeout(self._dur(tm.putaway_pickup))
        slot = self.putaway.choose(self, hu)
        if hu.get("incoming"):
            self.fwd_incoming[hu["sku"]] = self.fwd_incoming.get(hu["sku"], 0) - hu["qty"]
        if slot is None:
            self.inv.overflow[hu["sku"]] += hu["qty"]
            self.emit("putaway_blocked", "slot", None, worker=w.id, sku=hu["sku"], qty=hu["qty"],
                      volume=hu["volume"])
            return
        self.inv.claim_space(slot, hu["volume"], hu["sku"])
        node = int(lay.slot_node[slot])
        yield from self._goto(w, node, speed)
        yield self.env.timeout(self._dur(tm.shelf_store if t.kind == "putaway_shelf" else tm.putaway_store))
        self.inv.add(slot, hu["sku"], hu["qty"])
        self.emit("stored", "slot", slot, worker=w.id, node=lay.names[node], sku=hu["sku"],
                  qty=hu["qty"], slot=slot, volume=hu["volume"], info=hu.get("key"))

    _do_putaway_shelf = _do_putaway

    def _do_depalletize(self, w, t):
        p = t.payload
        yield from self._goto(w, p["src"], w.speed)
        yield self.env.timeout(self._dur(self.times.depal_base + self.times.depal_per_unit * p["qty"]))
        self.emit("depalletized", "delivery", None, worker=w.id, node=self.layout.names[p["src"]], sku=p["sku"],
                  qty=p["qty"], volume=p["volume"], info=p.get("key"))
        self._shelf_chunks(p["sku"], p["qty"], p["src"], p.get("key"), incoming=True)

    def _picked(self, w, node, slot, sku, qty, oid, info=None):
        self.inv.remove(slot, sku, qty)
        self.pick_lines[sku] = self.pick_lines.get(sku, 0) + 1
        self.emit("picked", "order", oid, worker=w.id, node=self.layout.names[node], order_id=oid, sku=sku,
                  qty=qty, slot=slot, volume=qty * self.uv[sku], info=info)

    def _finish_pick(self, w, t, speed):
        yield from self._goto(w, t.payload["dest"], speed)
        yield self.env.timeout(self._dur(self.times.pack_drop))
        for o in t.payload["orders"]:
            self._part_done(o)

    def _do_pick(self, w, t):
        lay, tm = self.layout, self.times
        for slot, sku, qty, oid in self.routing.order(self, w.node, t.payload["stops"]):
            node = int(lay.slot_node[slot])
            yield from self._goto(w, node, w.speed)
            yield self.env.timeout(self._dur(tm.pick_base + tm.pick_per_unit * qty))
            self._picked(w, node, slot, sku, qty, oid)
        yield from self._finish_pick(w, t, w.speed)

    def _do_pick_team(self, w, t):
        """Heavy Shelf parts: a second picker joins with a trolley; both walk and lift together."""
        lay, tm, h = self.layout, self.times, t.payload["helper"]
        d = lay.dist(h.node, w.node)
        if d > 0:                                              # helper walks to the lead and the pair starts
            dur = d / h.speed
            self.emit("move", "worker", h.id, worker=h.id, node=lay.names[h.node], node_to=lay.names[w.node],
                      duration=dur, info=f"{d:.1f}m")
            yield self.env.timeout(dur)
        h.node = w.node
        w.mates = [h]
        for slot, sku, qty, oid in self.routing.order(self, w.node, t.payload["stops"]):
            node = int(lay.slot_node[slot])
            yield from self._goto(w, node, w.speed)
            yield self.env.timeout(self._dur(tm.pick_base + tm.pick_heavy_per_unit * qty))
            self._picked(w, node, slot, sku, qty, oid, info="team")
        yield from self._finish_pick(w, t, w.speed)

    def _do_pick_forklift(self, w, t):
        """Racking (pallet positions) and oversize floor places: driver with forklift."""
        lay, tm = self.layout, self.times
        speed = self.sc.forklift_speed
        for slot, sku, qty, oid in self.routing.order(self, w.node, t.payload["stops"]):
            node = int(lay.slot_node[slot])
            yield from self._goto(w, node, speed)
            over = self.area[sku] == "oversize"
            yield self.env.timeout(self._dur(tm.pick_oversize * qty + tm.pick_base if over
                                           else tm.pick_racking_base + tm.pick_racking_per_unit * qty))
            self._picked(w, node, slot, sku, qty, oid, info="oversize" if over else "racking")
        yield from self._finish_pick(w, t, speed)

    def _do_deliver(self, w, t):
        """Forklift brings the Gitterboxen of a production order from the staging area to the production."""
        lay, speed = self.layout, self.sc.forklift_speed
        yield from self._goto(w, lay.GB, speed)
        yield self.env.timeout(self._dur(self.times.deliver_handover / 2))
        yield from self._goto(w, lay.PROD, speed)
        yield self.env.timeout(self._dur(self.times.deliver_handover / 2))
        oid = t.payload["order_id"]
        self.emit("shipped", "order", oid, worker=w.id, order_id=oid, qty=t.payload["boxes"],
                  info="on_time" if self.env.now <= t.due + 1e-6 else "late")
        self.gb_free += t.payload["boxes"]
        self._gb_release()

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
        speed = self.sc.forklift_speed
        try:
            vol = qty * self.uv[sku]
            yield from self._goto(w, int(lay.slot_node[src]), speed)
            yield self.env.timeout(self._dur(self.times.putaway_pickup))
            self.inv.remove(src, sku, qty)
            self.emit("replen_out", "slot", src, worker=w.id, node=lay.names[int(lay.slot_node[src])], sku=sku,
                      qty=qty, slot=src, volume=vol)
            hu = dict(sku=sku, qty=qty, volume=vol, src=int(lay.slot_node[src]), tier="forward",
                      strict=True, replenishment=True)
            slot = self.putaway.choose(self, hu)
            if slot is None:                      # nowhere to go: put it back
                self.inv.claim_space(src, vol, sku)
                self.inv.add(src, sku, qty)
                self.emit("replenish_blocked", "slot", src, worker=w.id, sku=sku, qty=qty)
                return
            self.inv.claim_space(slot, vol, sku)
            node = int(lay.slot_node[slot])
            yield from self._goto(w, node, speed)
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
            self.add_putaway(p["sku"], p["qty"], p["qty"] * self.uv[p["sku"]], self.layout.RET, key=p["return_id"],
                             returned=True)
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
