"""SimPy simulation engine: arrivals -> tasks -> dispatcher -> workers -> event log."""
from __future__ import annotations

import itertools
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import simpy

from ..core.eventlog import EventLog
from ..core.rng import RngStreams
from ..data.articles import apply_table as apply_article_table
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
    def __init__(self, sc: Scenario, wl: Workload, layout: Layout | None = None, env: simpy.Environment | None = None):
        self.sc = sc
        wl = apply_article_table(wl, sc.article_table)
        self.wl = apply_surge(wl, sc.disruptions.surge_day, sc.disruptions.surge_factor, sc.seed)
        wl = self.wl
        self.layout = layout or Layout(sc.layout)
        self.env = env if env is not None else simpy.Environment()      # a LiveEnvironment paces the run for the live view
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
        self.storage = make("storage", st.storage)
        lay = self.layout
        self.has_pallets = bool(lay.has_pallets)
        if self.has_pallets and not sc.walker_only:
            raise ValueError("pallet rows (layout.pallet_rows > 0) need walker_only: true")
        self.pallet_volume = float(lay.slot_vol[lay.slot_area == "pallet"].max()) if self.has_pallets else 0.0
        self.slot_reserve = lay.slot_reserve
        self._hz = {True: lay.slot_hazmat, False: ~lay.slot_hazmat}
        sk = wl.skus
        self.oversize = dict(zip(sk.sku, sk["oversize"] if "oversize" in sk else [False] * len(sk)))
        self.weight = dict(zip(sk.sku, sk["weight_kg"] if "weight_kg" in sk else [0.0] * len(sk)))
        self.heavy = {k: v >= sc.heavy_kg for k, v in self.weight.items()}
        self.handling = dict(zip(sk.sku, sk["handling"] if "handling" in sk else ["direct"] * len(sk)))
        self.putaway_mode = dict(zip(sk.sku, sk["putaway_mode"] if "putaway_mode" in sk else ["chaotic"] * len(sk)))
        self.fixed_location = dict(zip(sk.sku, sk["fixed_location"] if "fixed_location" in sk else [""] * len(sk)))
        self.fixed_slot: dict[str, int] = {}                  # sku -> its one fixed storage place (slot)
        if {"length_cm", "width_cm", "height_cm"} <= set(sk.columns):
            dd = np.sort(sk[["length_cm", "width_cm", "height_cm"]].to_numpy(float), axis=1)[:, ::-1]
        else:                                          # no dimensions known: assume a cube of the right volume
            dd = np.repeat(np.cbrt(sk.unit_volume.to_numpy(float) * 1000)[:, None], 3, axis=1)
        self.udims = dict(zip(sk.sku, map(tuple, dd)))
        shelf_vols = lay.slot_vol[lay.slot_area == "shelf"]          # goods go to the shelf in chunks that fit a slot
        self.chunk_volume = (min(sc.shelf_chunk_volume, float(shelf_vols.max())) if shelf_vols.size
                             else sc.shelf_chunk_volume)
        self._slot_dim_types = np.unique(lay.slot_dims, axis=0)
        shelf_dims = np.unique(lay.slot_dims[lay.slot_area == "shelf"], axis=0)
        flag = dict(zip(sk.sku, sk["racking"] if "racking" in sk else [False] * len(sk)))
        self.area: dict[str, str] = {}              # storage area per SKU: shelf | racking | oversize
        for sku in sk.sku:
            d = self.udims[sku]
            fits_shelf = bool(any(all(d[i] <= r[i] + 1e-9 for i in range(3)) for r in shelf_dims))
            self.area[sku] = ("shelf" if sc.walker_only else
                              "oversize" if self.oversize[sku] else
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
        self.inbound_buf = simpy.Container(self.env, capacity=max(1, sc.inbound.buffer_pallets), init=0)   # pallets in the inbound area
        self.forklifts_free = sc.forklifts      # total - in use (broken ones are still counted here)
        self.forklifts_down = 0
        self.trolleys_free = sc.trolleys
        self.gb_free = sc.gitterboxen
        self.gb_queue: list[dict] = []
        self.tasks: dict[str, list[Task]] = {k: [] for k in (
            "pick", "pick_team", "pick_forklift", "putaway", "putaway_shelf", "depalletize", "unload", "replenish",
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
                if self.has_pallets and "putaway_shelf" in skills:    # inbound people also bring pallets to the rack and replenish
                    skills += [x for x in ("putaway", "replenish") if x not in skills]
                if sc.inbound.trucks and "depalletize" in skills and "unload" not in skills:    # receivers unload the trucks
                    skills.append("unload")
                if "pick" in skills and "pick_team" not in skills:    # pickers can team up for heavy parts
                    skills.append("pick_team")
                self.workers.append(Worker(f"{g.role}{n_role[g.role]}", g.role, skills, g.speed,
                                           self.layout.index[g.start], tuple(g.shift)))
        self.t_end = wl.horizon + sc.drain_days * DAY

    # ------------------------------------------------------------------ helpers
    def emit(self, event, entity_type="", entity_id=None, **kw):
        self.log.emit(self.env.now, event, entity_type, entity_id, **kw)

    def _dur(self, mean: float, stream="handling", noise: float | None = None, dist: str = "lognormal") -> float:
        s = self.times.noise if noise is None else noise
        g = self.rng.get(stream)
        if dist == "normal":                              # mean-preserving up to the cut-off at 10 % of the mean
            return float(max(0.1 * mean, mean * (1.0 + s * g.standard_normal())))
        return float(mean * g.lognormal(-s * s / 2, s))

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
            area = "pallet" if self.has_pallets else "racking"   # (hazmat goods never stand in the normal Racking)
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
    def _assign_fixed_slots(self, file_slots: dict | None = None):
        """Fixed articles get ONE storage place: the one named in `fixed_location` (a bay node 'A5_3' or one of its
        compartments 'A5_3-2'); without one, the closest suitable free place to packing, fast movers first.
        A fixed article that cannot get a place is treated as chaotic (event `fixed_unassigned`)."""
        lay, inv = self.layout, self.inv
        by_name = {nm: s for s, nm in lay.slot_sublocation_names.items()}
        fixed = [k for k, v in self.putaway_mode.items() if v == "fixed" and self.area[k] == "shelf"]
        taken: set[int] = set()

        file_slots = file_slots or {}                          # slot -> SKU placed there by the initial stock file

        def free_ok(sku):
            m = (self.slot_ok(sku, "forward") & (lay.slot_vol >= self.uv[sku] - 1e-9)).copy()
            blocked = taken | {s for s, k in file_slots.items() if k != sku}
            if blocked:
                m[list(blocked)] = False
            return m

        def place(sku, slot):
            self.fixed_slot[sku] = int(slot)
            inv.fixed_for[int(slot)] = sku
            taken.add(int(slot))
            self.log.emit(0.0, "fixed_slot", "slot", int(slot), node=lay.names[lay.slot_node[slot]], sku=sku,
                          slot=int(slot))

        rest = []
        for sku in fixed:                                      # explicit assignments first
            loc = str(self.fixed_location.get(sku) or "").strip()
            if not loc:
                rest.append(sku)
                continue
            ok = free_ok(sku)
            if loc in by_name:
                cand = [by_name[loc]] if ok[by_name[loc]] else []
            else:
                node = lay.index.get(loc)
                cand = [] if node is None else [int(s) for s in np.flatnonzero((lay.slot_node == node) & ok)]
            if cand:
                place(sku, cand[0])
            else:
                self.log.emit(0.0, "fixed_unassigned", "sku", None, sku=sku, info=f"no free place at '{loc}'")
        rest.sort(key=lambda k: (self.turnover_pct(k, False), k))      # fast movers first
        dist = lay.D[lay.PACK, lay.slot_node]
        for sku in rest:
            idx = np.flatnonzero(free_ok(sku))
            if idx.size == 0:
                self.log.emit(0.0, "fixed_unassigned", "sku", None, sku=sku, info="no free place")
                continue
            place(sku, idx[np.argmin(dist[idx])])

    def _choose_slot(self, hu):
        """Where a handling unit goes: its article's fixed place, else the putaway strategy (chaotic storage)."""
        sku = hu["sku"]
        fs = self.fixed_slot.get(sku)
        if fs is None or self.tier_of(hu) != "forward":
            return self.putaway.choose(self, hu)
        if self.inv.free[fs] >= hu["volume"] - 1e-9 and self.inv.slot_accepts(fs, sku):
            return fs
        return None if self.sc.fixed_full == "block" else self.putaway.choose(self, hu)

    def _seed_file(self):
        """Initial stock from a file: one row per compartment (SKU + units); rows that do not fit are skipped."""
        from ..data import initial_fill as fill
        lay = self.layout
        rows, issues = fill.check_rows(fill.read_file(self.sc.initial_stock_file), lay, self.wl.skus, self.sc.walker_only)
        return rows, issues

    def _place_rows(self, rows):
        lay, inv = self.layout, self.inv
        extra = []
        for r in rows.itertuples(index=False):
            slot, sku, qty = int(r.slot), r.sku, int(r.qty)
            if not inv.slot_accepts(slot, sku):
                extra.append(dict(row=0, location=r.location, sku=sku, problem="place belongs to another fixed article"))
                continue
            vol = qty * self.uv[sku]
            inv.claim_space(slot, vol, sku)
            inv.add(slot, sku, qty)
            self.log.emit(0.0, "stock_init", "slot", slot, node=lay.names[lay.slot_node[slot]], sku=sku, qty=qty,
                          slot=slot, volume=vol)
        return extra

    def _seed_random(self, rng):
        """Random start picture: `initial_fill` of the shelf compartments is occupied, split over ABC classes by
        `initial_abc_share`; inside a class the SKUs are drawn by demand; each compartment is filled to a random level."""
        from ..data.initial_fill import abc_shares
        lay, inv, sc = self.layout, self.inv, self.sc
        shelf = np.flatnonzero(lay.slot_area == "shelf")
        target = int(round(min(1.0, max(0.0, sc.initial_fill)) * len(shelf)))
        shares = abc_shares(*(float(sc.initial_abc_share.get(c, 0.0)) for c in "ABC"))
        skus = [k for k in self.wl.skus.sku if self.area[k] == "shelf"]
        classes = {c: [k for k in skus if self.abc.get(k) == c] for c in "ABC"}
        shares = {c: s for c, s in shares.items() if classes[c]}
        tot = sum(shares.values()) or 1.0
        raw = {c: target * s / tot for c, s in shares.items()}
        n_c = {c: int(v) for c, v in raw.items()}
        for c in sorted(raw, key=lambda c: raw[c] - n_c[c], reverse=True)[:target - sum(n_c.values())]:
            n_c[c] += 1
        lo = min(1.0, max(0.01, sc.initial_slot_fill_min))
        for c, n in n_c.items():
            ks = classes[c]
            w = np.array([self.daily_demand.get(k, 0.0) + 1e-3 for k in ks])
            draws = rng.choice(len(ks), size=n, p=w / w.sum())
            for j in draws:
                sku = ks[int(j)]
                uv = self.uv[sku]
                empty = inv.free >= lay.slot_vol - 1e-9
                ok = np.flatnonzero(empty & inv.compatible_mask(sku) & self.slot_ok(sku, "forward")
                                    & (lay.slot_vol >= uv - 1e-9))
                fs = self.fixed_slot.get(sku)
                if fs is not None and empty[fs] and fs not in inv.sku_slots.get(sku, {}):
                    slot = fs                                      # a fixed article's first place is its own
                elif ok.size:
                    slot = int(rng.choice(ok))
                else:
                    continue
                qty = max(1, int(rng.uniform(lo, 1.0) * lay.slot_vol[slot] // uv))
                qty = min(qty, max(1, int(lay.slot_vol[slot] // uv)))
                inv.claim_space(slot, qty * uv, sku)
                inv.add(slot, sku, qty)
                self.log.emit(0.0, "stock_init", "slot", slot, node=lay.names[lay.slot_node[slot]], sku=sku, qty=qty,
                              slot=slot, volume=qty * uv)

    def _initial_report(self, mode, issues=None):
        import pandas as pd
        lay, inv = self.layout, self.inv
        shelf = lay.slot_area == "shelf"
        occupied = int(sum(1 for s in inv.slot_sku if shelf[s]))
        vol = float(lay.slot_vol[shelf].sum())
        used = float((lay.slot_vol[shelf] - inv.free[shelf]).sum())
        self.initial_report = dict(mode=mode, compartments=int(shelf.sum()), occupied=occupied,
                                   fill_slots=occupied / max(1, int(shelf.sum())), fill_volume=used / max(vol, 1e-9),
                                   skus=len({k for k in inv.slot_sku.values()}),
                                   issues=issues if issues is not None else pd.DataFrame(
                                       columns=["row", "location", "sku", "problem"]))

    def seed_inventory(self):
        rng = self.rng.get("init")
        lay, fmax = self.layout, self.chunk_volume
        mode = self.sc.initial_stock
        if mode not in ("demand", "file", "random"):
            raise ValueError("initial_stock must be demand | file | random")
        rows = issues = None
        if mode == "file":
            if not self.sc.initial_stock_file:
                raise ValueError("initial_stock: file needs initial_stock_file")
            rows, issues = self._seed_file()
            for loc, sku in zip(rows.location, rows.sku):          # a fixed article without a place lives where the file puts it
                if self.putaway_mode.get(sku) == "fixed" and not str(self.fixed_location.get(sku) or "").strip():
                    self.fixed_location[sku] = loc
        self._assign_fixed_slots(dict(zip(rows.slot.astype(int), rows.sku)) if mode == "file" else None)
        if mode == "file":
            import pandas as pd
            extra = self._place_rows(rows)
            if extra:
                issues = pd.concat([issues, pd.DataFrame(extra)], ignore_index=True)
        elif mode == "random":
            self._seed_random(rng)
        for sku, qty in zip(self.wl.initial_stock.sku, self.wl.initial_stock.qty):
            uv = self.uv[sku]
            rack = (self.has_pallets and self.area[sku] == "shelf" and not self.hazmat.get(sku)
                    and self.storage.choose(self, sku, int(qty), qty * uv, seeding=True) == "rack")
            if mode != "demand" and self.area[sku] == "shelf" and not rack:   # shelf stock comes from the file / random picture
                continue
            maxq = max(1, int(min(self.sc.workload.max_hu_volume, self.pallet_volume or 1e18) // uv))
            if self.area[sku] == "shelf" and rack and mode != "demand":
                parts, rem = [], int(qty)              # the Shelf is filled from the file / random picture; the stock is on pallets
            elif self.area[sku] == "shelf":            # a pick face on the Shelf, the rest as pallets in the Racking
                fwd = min(int(qty), max(1, int(fmax // uv)))
                parts, rem = [(fwd, "forward")], int(qty) - fwd
                if (self.hazmat.get(sku) or self.sc.walker_only) and not rack:   # everything on shelves, in shelf-sized portions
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
                if idx.size == 0 and self.area[sku] == "shelf" and not self.has_pallets:
                    idx = np.flatnonzero((self.inv.free >= vol) & compatible & self.slot_ok(sku, "forward" if tier == "reserve" else "reserve"))
                if idx.size == 0:
                    self.inv.overflow[sku] += q
                    continue
                fs = self.fixed_slot.get(sku)
                own = [i for i in idx if int(i) in self.inv.sku_slots.get(sku, {})]   # keep a SKU together
                slot = fs if (fs is not None and tier == "forward" and fs in idx) else int(rng.choice(own if own else idx))
                self.inv.claim_space(slot, vol, sku)
                self.inv.add(slot, sku, q)
                self.log.emit(0.0, "stock_init", "slot", slot, node=lay.names[lay.slot_node[slot]],
                              sku=sku, qty=q, slot=slot, volume=vol)
        self._initial_report(mode, issues)

    def _arrival_events(self):
        ev = []
        od = self.wl.orders if "kind" in self.wl.orders else self.wl.orders.assign(kind="customer")
        o = od.groupby("order_id", sort=False).agg(
            ts=("ts", "first"), due=("due_ts", "first"), kind=("kind", "first"), skus=("sku", list), qtys=("qty", list))
        for oid, ts, due, kind, skus, qtys in zip(o.index, o.ts, o.due, o.kind, o.skus, o.qtys):
            ev.append((float(ts), "order", dict(id=oid, ts=float(ts), due=float(due), kind=str(kind),
                                                lines=list(zip(skus, map(int, qtys))))))
        if self.sc.inbound.trucks:                       # goods arrive on trucks, unloaded pallet by pallet
            from ..data.trucks import build_trucks
            for tr in build_trucks(self.sc, self.wl, self.uv):
                ev.append((tr["ts"], "truck", tr))
        else:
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
                  info=f"due={o['due']:.0f};kind={o.get('kind', 'customer')};"
                       + "lines=" + "|".join(f"{sk}:{int(q)}" for sk, q in o["lines"]))
        self.release.on_arrival(self, o)

    def release_order(self, o):
        self.release_batch([o])

    def order_volume(self, o) -> float:
        return sum(q * self.uv[sku] for sku, q in o["lines"])

    def order_keys(self, o, level: str) -> set:
        """What an order will (approximately) visit, at the given level: sku | slot | node | aisle (nearest stocked slot
        per line, no reservation)."""
        if level == "sku":
            return {sku for sku, _ in o["lines"]}
        lay, out = self.layout, set()
        for sku, _ in o["lines"]:
            slots = self.inv.sku_slots.get(sku)
            if slots:
                s = min(slots, key=lambda x: (bool(lay.slot_reserve[x]), lay.D[lay.PACK, lay.slot_node[x]]))
                out.add(int(s) if level == "slot" else int(lay.slot_node[s]) if level == "node" else int(lay.aisle_of[lay.slot_node[s]]))
        return out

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
            got = self.inv.allocate(sku, qty, ref, allow_pallet=self.sc.pick_from_rack)
            short = qty - sum(q for _, q in got)
            if short:
                self.emit("line_short", "order", o["id"], order_id=o["id"], sku=sku, qty=short)
            for slot, q in got:
                st = ((reg, team)[bool(self.heavy.get(sku)) and not self.sc.walker_only]
                      if lay.slot_area[slot] in ("shelf", "pallet") else big)
                st.append((slot, sku, q, o["id"]))
            self._check_replen(sku)
        return reg, team, big

    def _carrier(self, stops, production=False):
        """Walker-only: how a pick tour is walked. Production -> trolley (ends in the Gitterbox); customer tours
        with a heavy article -> trolley (ends at the packing area); otherwise a bin (ends at the packing area)."""
        if not self.sc.walker_only:
            return None
        if production or any(self.heavy.get(st[1]) for st in stops):
            return "trolley"
        return "bin"

    def batch_fits(self, orders) -> bool:
        """Walker-only: do these customer orders fit on ONE tour? The tour goes by trolley if one article is heavy,
        else by bin; each carrier has a volume and a weight capacity. (One order alone always goes.)"""
        cust = [o for o in orders if o.get("kind", "customer") != "production"]
        if not self.sc.walker_only or len(cust) < 2:
            return True
        vol = kg = 0.0
        heavy = False
        for o in cust:
            for sku, q in o["lines"]:
                vol += q * self.uv[sku]
                kg += q * self.weight.get(sku, 0.0)
                heavy = heavy or bool(self.heavy.get(sku))
        sc = self.sc
        cap_v, cap_kg = (sc.trolley_volume_l, sc.trolley_kg) if heavy else (sc.bin_volume_l, sc.bin_kg)
        return vol <= cap_v + 1e-9 and kg <= cap_kg + 1e-9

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
                          order_id=ords[0]["id"], orders=ords, stops=stops, dest=lay.PACK,
                          carrier=self._carrier(stops))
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
                          stops=reg, dest=lay.GB, carrier=self._carrier(reg, production=True))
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
                              needs_forklift=not self.sc.walker_only)     # walker-only: a walker pushes the boxes
            elif self.sc.walker_only:           # the outbound walker hands the order over; no packing step
                if self.sc.pack_by_steps and self.times.pack_steps:
                    return True                 # ... unless packing phases are defined: the caller packs
                self.emit("packed", "order", o["id"], order_id=o["id"])
                self.staged.append({"order_id": o["id"], "due": o["due"]})
            else:
                self.add_task("pack", self.layout.PACK, due=o["due"], order_id=o["id"], n_lines=o["n_lines"],
                              n_os=o["n_os"])

    def _check_replen(self, sku, periodic=False):
        if sku in self.replen_pending or self.area[sku] != "shelf":
            return
        if not periodic and not self.replen.on_pick:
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

    def _on_truck(self, tr):
        self.env.process(self._truck(tr))

    def _truck(self, tr):
        """A truck docks at a gate; its pallets are unloaded one after the other (forklift + receiver) into the inbound
        area. Blocks while the inbound area is full."""
        n, t0 = len(tr["pallets"]), self.env.now
        self.emit("truck_arrived", "truck", tr["id"], qty=n)
        with self.docks.request() as req:
            yield req
            self.emit("truck_docked", "truck", tr["id"], qty=n, duration=self.env.now - t0)
            for i, (sku, qty) in enumerate(tr["pallets"]):
                tw = self.env.now
                yield self.inbound_buf.put(1)                      # a free place in the inbound area
                if self.env.now > tw + 1e-9:
                    self.emit("inbound_full", "truck", tr["id"], duration=self.env.now - tw, info=f"pallet {i + 1}/{n}")
                done = self.env.event()
                self.add_task("unload", self.layout.IN, sku=sku, qty=qty, volume=qty * self.uv[sku], src=self.layout.IN,
                              key=f"{tr['id']}:{i}", truck=tr["id"], pos=(i, n), needs_forklift=True, done=done)
                yield done
        self.emit("truck_departed", "truck", tr["id"], qty=n, duration=self.env.now - t0)

    def _free_inbound(self, p):
        if p.get("inb"):
            p["inb"] = False
            self.inbound_buf.get(1)

    def add_putaway(self, sku, qty, vol, src, key=None, returned=False, inb=False):
        """Route a handling unit: Shelf SKUs are depalletized and carried to the Shelf in chunks (returns come
        loose and go straight to the Shelf); a pallet stays whole in the Racking when the Shelf is stocked well
        enough. Racking/oversize SKUs always go as pallet with a forklift."""
        if self.area[sku] == "shelf":
            if returned:
                return self._shelf_chunks(sku, qty, src, key)
            if self.has_pallets and not self.hazmat.get(sku):
                n_shelf, n_rack = self.storage.split(self, sku, qty, vol)
                if n_rack and n_shelf:                                    # partly to the fixed place, the rest stays on the pallet
                    self.fwd_incoming[sku] = self.fwd_incoming.get(sku, 0) + n_shelf
                    self.add_task("depalletize", src, sku=sku, qty=n_shelf, volume=n_shelf * self.uv[sku], src=src,
                                  key=f"{key}.s" if key is not None else None, inb=False)
                    return self._rack_pallets(sku, n_rack, src, f"{key}.r" if key is not None else None, inb)
                if n_rack:
                    return self._rack_pallets(sku, qty, src, key, inb)
            dd = self.daily_demand.get(sku, 0.0)
            have = self.inv.available(sku, False) + self.fwd_incoming.get(sku, 0)
            if self.hazmat.get(sku) or self.sc.walker_only or have < self.sc.forward_cover_days * dd:
                self.fwd_incoming[sku] = self.fwd_incoming.get(sku, 0) + qty
                return self.add_task("depalletize", src, sku=sku, qty=qty, volume=vol, src=src, key=key, inb=inb)
        self.add_task("putaway", src, sku=sku, qty=qty, volume=vol, src=src, key=key, tier="reserve",
                      needs_forklift=True, inb=inb)

    def _rack_pallets(self, sku, qty, src, key, inb=False):
        """The delivery stays on pallets (one pallet place each) and is driven into the rack with the forklift."""
        per = max(1, int(self.pallet_volume // self.uv[sku]))
        j = 0
        while qty > 0:
            c = min(qty, per)
            self.add_task("putaway", src, sku=sku, qty=c, volume=c * self.uv[sku], src=src, tier="reserve", rack=True,
                          key=f"{key}.p{j}" if key is not None else None, needs_forklift=True, inb=inb and j == 0)
            qty -= c
            j += 1

    def _shelf_chunks(self, sku, qty, src, key, incoming=False):
        uv = self.uv[sku]
        cu = max(1, int(self.chunk_volume // uv))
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
                    if t.payload.get("carrier") == "trolley" and self.trolleys_free <= 0:
                        continue                                   # walker-only: all trolleys are out on tours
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
            if t.payload.get("carrier") == "trolley":
                self.trolleys_free -= 1
                t.payload["trolley_held"] = True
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
        for x in t.payload.get("orders") or ():       # who works on which order (order overview of the 2D view)
            self.emit("order_picking", "order", x["id"], worker=w.id, order_id=x["id"], info=t.kind)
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
            if t.payload.get("trolley_held"):
                self.trolleys_free += 1
            self._leave(w)
            w.busy = False
            self._wake_dispatcher()

    # ------------------------------------------------------------------ task bodies
    def _do_putaway(self, w, t):
        hu, lay, tm = t.payload, self.layout, self.times
        speed = self.sc.forklift_speed if hu.get("forklift") else w.speed
        fk = bool(hu.get("forklift")) and lay.FK is not None          # the forklift stands at its station
        if fk:
            yield from self._goto(w, lay.FK, w.speed)
        yield from self._goto(w, hu["src"], speed)
        yield self.env.timeout(self._dur(tm.putaway_pickup))
        slot = self._choose_slot(hu)
        if hu.get("incoming"):
            self.fwd_incoming[hu["sku"]] = self.fwd_incoming.get(hu["sku"], 0) - hu["qty"]
        if not (slot is None and hu.get("rack")):                    # the pallet has left the inbound area
            self._free_inbound(hu)
        if slot is None and hu.get("rack"):                          # rack full: depalletize to the Shelf instead
            self.emit("rack_full", "slot", None, worker=w.id, sku=hu["sku"], qty=hu["qty"], volume=hu["volume"])
            self.fwd_incoming[hu["sku"]] = self.fwd_incoming.get(hu["sku"], 0) + hu["qty"]
            self.add_task("depalletize", hu["src"], sku=hu["sku"], qty=hu["qty"], volume=hu["volume"], src=hu["src"],
                          key=hu.get("key"), inb=hu.get("inb", False))
            if fk:
                yield from self._goto(w, lay.FK, speed)
            return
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
        if fk:                                                       # bring the forklift back to its station
            yield from self._goto(w, lay.FK, speed)

    _do_putaway_shelf = _do_putaway

    def _do_depalletize(self, w, t):
        p = t.payload
        yield from self._goto(w, p["src"], w.speed)
        steps, tm = self.times.depal_steps, self.times
        mean = (sum(max(0.0, s_.seconds + s_.per_unit * p["qty"]) for s_ in steps) if steps
                else tm.depal_base + tm.depal_per_unit * p["qty"])
        yield from self._steps_wait(w, "depal", steps, self._dur(mean), p["sku"], p["qty"], p.get("key"), entity="delivery")
        self._free_inbound(p)
        self.emit("depalletized", "delivery", None, worker=w.id, node=self.layout.names[p["src"]], sku=p["sku"],
                  qty=p["qty"], volume=p["volume"], info=p.get("key"))
        self._shelf_chunks(p["sku"], p["qty"], p["src"], p.get("key"), incoming=True)

    def _do_unload(self, w, t):
        """Unload one pallet from the truck at the gate (forklift) and put it down in the inbound area; the pallet is then
        routed like a delivery (Shelf: depalletize / rack: forklift)."""
        p, lay, tm = t.payload, self.layout, self.times
        if lay.FK is not None:
            yield from self._goto(w, lay.FK, w.speed)                # fetch the forklift
        yield from self._goto(w, lay.IN, self.sc.forklift_speed)    # drive to the gate / inbound area
        steps = self._scoped(tm.unload_steps, p["pos"])
        mean = sum(max(0.0, s_.seconds + s_.per_unit * p["qty"]) for s_ in steps)
        yield from self._steps_wait(w, "unload", steps, self._dur(mean), p["sku"], p["qty"], p["key"], entity="delivery")
        self.emit("pallet_unloaded", "delivery", p["key"], worker=w.id, node=lay.names[lay.IN], sku=p["sku"], qty=p["qty"],
                  volume=p["volume"], info=p["truck"])
        self.add_putaway(p["sku"], p["qty"], p["volume"], lay.IN, key=p["key"], inb=True)
        p["done"].succeed()
        if lay.FK is not None:
            yield from self._goto(w, lay.FK, self.sc.forklift_speed)  # bring the forklift back

    def _picked(self, w, node, slot, sku, qty, oid, info=None):
        self.inv.remove(slot, sku, qty)
        self.pick_lines[sku] = self.pick_lines.get(sku, 0) + 1
        self.emit("picked", "order", oid, worker=w.id, node=self.layout.names[node], order_id=oid, sku=sku,
                  qty=qty, slot=slot, volume=qty * self.uv[sku], info=info)

    def _finish_pick(self, w, t, speed):
        yield from self._goto(w, t.payload["dest"], speed)
        yield self.env.timeout(self._dur(self.times.pack_drop))
        for o in t.payload["orders"]:
            if self._part_done(o):                                      # walker-only with packing phases: the picker packs
                yield from self._pack_order(w, o["id"], o["n_lines"], o["due"])

    @staticmethod
    def _scoped(steps, pos):
        """Phases that apply to line i of n lines done in one stop (first / last scope; all lines: scope 'line')."""
        i, n = pos
        return [s for s in steps if s.scope == "line" or (s.scope == "first" and i == 0) or (s.scope == "last" and i == n - 1)]

    def _handle_article(self, w, sku, qty, oid, pos=(0, 1)):
        """Extra work at the shelf by article type: unpack (out of the carton) or repack (out of the carton, new
        packaging, relabel); "direct" articles are just taken."""
        kind, tm = self.handling.get(sku, "direct"), self.times
        all_steps = getattr(tm, f"{kind}_steps")
        if kind == "direct" and not all_steps:                   # no extra steps defined: the article is just taken
            return
        steps = self._scoped(all_steps, pos)
        if all_steps and not steps:                              # every phase is done by another line of this stop
            return
        if len(steps) == len(all_steps):
            mean = getattr(tm, f"{kind}_base") + getattr(tm, f"{kind}_per_unit") * qty
        else:                                                    # some phases are done once per stop: their sum
            mean = 0.0
        if mean <= 0:                                            # no total given: the steps define the time
            mean = sum(max(0.0, s.seconds + s.per_unit * qty) for s in steps)
        dur = self._dur(mean, noise=getattr(tm, f"{kind}_noise"), dist=getattr(tm, f"{kind}_dist"))
        self.emit("handling", "order", oid, worker=w.id, order_id=oid, sku=sku, qty=qty, duration=dur, info=kind)
        yield from self._steps_wait(w, kind, steps, dur, sku, qty, oid)

    def _steps_wait(self, w, kind, steps, dur, sku, qty, oid, entity="order"):
        """Wait `dur` seconds, split over named steps in proportion to their weights (logged for the hover text)."""
        weights = [max(0.0, s.seconds + s.per_unit * qty) for s in steps]
        if not self.sc.log_steps or not steps or sum(weights) <= 0:
            yield self.env.timeout(dur)
            return
        total = sum(weights)
        for i, (s, wgt) in enumerate(zip(steps, weights), start=1):
            d = dur * wgt / total
            self.emit("handling_step", entity, oid, worker=w.id, order_id=oid if entity == "order" else None, sku=sku, qty=qty,
                      duration=d, info=f"{kind}|{s.name}|{i}/{len(steps)}")
            yield self.env.timeout(d)

    def _do_pick(self, w, t):
        lay, tm = self.layout, self.times
        carrier = t.payload.get("carrier")
        trolley = carrier == "trolley"
        speed = w.speed * (self.sc.trolley_speed_factor if trolley else 1.0)
        ordered = list(self.routing.order(self, w.node, t.payload["stops"]))
        if self.sc.merge_stops:                                        # lines at the same shelf place = one stop
            by_slot: dict = {}
            for st_ in ordered:
                by_slot.setdefault(st_[0], []).append(st_)
            stops = list(by_slot.values())
        else:
            stops = [[st_] for st_ in ordered]
        for group in stops:
            node = int(lay.slot_node[group[0][0]])
            yield from self._goto(w, node, speed)
            for i, (slot, sku, qty, oid) in enumerate(group):
                pos = (i, len(group))
                heavy = trolley and bool(self.heavy.get(sku))          # heavy unit onto the trolley takes longer
                all_psteps = getattr(tm, f"{self.handling.get(sku, 'direct')}_pick_steps") or tm.pick_steps
                psteps = self._scoped(all_psteps, pos)
                if psteps:                                             # the pick time is the sum of its phases
                    line_s, unit_s = sum(s_.seconds for s_ in psteps), sum(s_.per_unit for s_ in psteps)
                elif not all_psteps:                                   # no phases defined: the two totals
                    line_s, unit_s = tm.pick_base, tm.pick_per_unit
                else:
                    line_s = unit_s = 0.0
                if heavy:
                    unit_s = tm.pick_heavy_per_unit
                if line_s + unit_s * qty > 0:
                    yield from self._steps_wait(w, "pick", psteps, self._dur(line_s + unit_s * qty), sku, qty, oid)
                if lay.slot_area[slot] == "pallet":                    # carton from a rack pallet: higher levels take longer
                    lvl = int(lay.slot_level[slot])
                    dur = self._dur(tm.rack_pick_base + tm.rack_pick_level_s * (lvl - 1))
                    self.emit("rack_pick", "order", oid, worker=w.id, order_id=oid, node=lay.names[node], sku=sku,
                              qty=qty, slot=slot, duration=dur, info=f"level {lvl}")
                    yield self.env.timeout(dur)
                self._picked(w, node, slot, sku, qty, oid, info=carrier)
                yield from self._handle_article(w, sku, qty, oid, pos)
        yield from self._finish_pick(w, t, speed)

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
        """Forklift (walker-only: a walker) brings the Gitterboxen of a production order from the staging area to the
        production."""
        lay, speed = self.layout, (w.speed if self.sc.walker_only else self.sc.forklift_speed)
        yield from self._goto(w, lay.GB, speed)
        yield self.env.timeout(self._dur(self.times.deliver_handover / 2))
        yield from self._goto(w, lay.PROD, speed)
        yield self.env.timeout(self._dur(self.times.deliver_handover / 2))
        oid = t.payload["order_id"]
        self.emit("shipped", "order", oid, worker=w.id, order_id=oid, qty=t.payload["boxes"],
                  info="on_time" if self.env.now <= t.due + 1e-6 else "late")
        self.gb_free += t.payload["boxes"]
        self._gb_release()

    def _pack_phases(self, w, oid, n_lines):
        """The packing phases one after the other (walking to the node of a phase first, if it has one)."""
        steps, lay = self.times.pack_steps, self.layout
        for i, s in enumerate(steps, start=1):
            n = lay.index.get(s.walk_to) if s.walk_to else None
            if n is not None:
                yield from self._goto(w, int(n), w.speed)
            d = self._dur(max(0.0, s.seconds + s.per_unit * n_lines))
            if self.sc.log_steps:
                self.emit("handling_step", "order", oid, worker=w.id, order_id=oid, qty=n_lines, duration=d,
                          info=f"pack|{s.name}|{i}/{len(steps)}")
            yield self.env.timeout(d)

    def _pack_order(self, w, oid, n_lines, due):
        """Walker-only: the picker packs the order at a pack station after dropping the pick."""
        t0 = self.env.now
        with self.pack_stations.request() as req:
            yield req
            self.emit("order_packing", "order", oid, worker=w.id, order_id=oid)
            if self.env.now > t0:
                self.emit("pack_wait", "worker", w.id, worker=w.id, duration=self.env.now - t0)
            yield from self._pack_phases(w, oid, n_lines)
        self.emit("packed", "order", oid, worker=w.id, order_id=oid)
        self.staged.append({"order_id": oid, "due": due})

    def _do_pack(self, w, t):
        yield from self._goto(w, self.layout.PACK, w.speed)
        t0 = self.env.now
        with self.pack_stations.request() as req:
            yield req
            self.emit("order_packing", "order", t.payload["order_id"], worker=w.id, order_id=t.payload["order_id"])
            if self.env.now > t0:
                self.emit("pack_wait", "worker", w.id, worker=w.id, duration=self.env.now - t0)
            if self.sc.pack_by_steps and self.times.pack_steps:
                yield from self._pack_phases(w, t.payload["order_id"], t.payload["n_lines"])
            else:
                yield self.env.timeout(self._dur(self.times.pack_base + self.times.pack_per_line * t.payload["n_lines"]
                                               + self.times.pack_oversize * t.payload.get("n_os", 0)))
        oid = t.payload["order_id"]
        self.emit("packed", "order", oid, worker=w.id, order_id=oid)
        self.staged.append({"order_id": oid, "due": t.due})

    def _replen_scan(self):
        """Rounds: every `interval_min` minutes all articles with reserve stock are checked for replenishment."""
        while True:
            yield self.env.timeout(self.replen.interval_min * 60.0)
            for sku in list(self.inv.sku_slots):
                self._check_replen(sku, periodic=True)

    def _do_replenish(self, w, t):
        p, lay = t.payload, self.layout
        sku, qty, src = p["sku"], p["qty"], p["slot"]
        speed = self.sc.forklift_speed
        fk = lay.FK is not None
        try:
            vol = qty * self.uv[sku]
            if fk:
                yield from self._goto(w, lay.FK, w.speed)             # fetch the forklift
            yield from self._goto(w, int(lay.slot_node[src]), speed)
            yield self.env.timeout(self._dur(self.times.putaway_pickup))
            if lay.slot_area[src] == "pallet":                        # open the pallet, take the cartons
                yield self.env.timeout(self._dur(self.times.rack_replen_s))
            self.inv.remove(src, sku, qty)
            self.emit("replen_out", "slot", src, worker=w.id, node=lay.names[int(lay.slot_node[src])], sku=sku,
                      qty=qty, slot=src, volume=vol)
            hu = dict(sku=sku, qty=qty, volume=vol, src=int(lay.slot_node[src]), tier="forward",
                      strict=True, replenishment=True)
            slot = self._choose_slot(hu)
            if slot is None:                      # nowhere to go: put it back
                self.inv.claim_space(src, vol, sku)
                self.inv.add(src, sku, qty)
                self.emit("replenish_blocked", "slot", src, worker=w.id, sku=sku, qty=qty)
                if fk:
                    yield from self._goto(w, lay.FK, speed)
                return
            self.inv.claim_space(slot, vol, sku)
            node = int(lay.slot_node[slot])
            yield from self._goto(w, node, speed)
            yield self.env.timeout(self._dur(self.times.putaway_store))
            self.inv.add(slot, sku, qty)
            self.emit("replenished", "slot", slot, worker=w.id, node=lay.names[node], sku=sku, qty=qty,
                      slot=slot, volume=vol, info=f"from {src}")
            if fk:
                yield from self._goto(w, lay.FK, speed)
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
                      duration=(w.shift[1] - w.shift[0]) * 3600 * n_days,
                      qty=w.shift[0], volume=w.shift[1])          # shift start / end hour (for the labels in the 2D view)
        if self.replen.interval_min > 0:
            self.env.process(self._replen_scan())
        proc = self.release.process(self)
        if proc is not None:
            self.env.process(proc)
        self.env.process(self._arrivals(self._arrival_events()))
        self.env.run(until=self.t_end)
        return self.log
