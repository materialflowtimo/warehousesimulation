"""Interactive player for the 2D view: the browser runs its own clock and computes every worker's position from
compact movement data, so the whole run can be watched, with the speed changed at any time (1x ... 10000x).

PlayerBuilder(layout)
    .static(horizon)   what never changes: plan, graph, zones, compartments (JSON-serialisable dict)
    .chunk(events)     the movement / task / step / stock data of a block of events; the lookup tables (paths, kinds,
                       steps, SKUs) only contain NEW entries, so chunks can be appended one after another
build(ev, layout, t_end) / page(...)   recorded run: everything in one self-contained HTML page
The live view (ui/live_server.py) uses the same two methods and sends chunks while the simulation runs.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..core.eventlog import COLUMNS
from ..model.layout import Layout, PLAN_HEIGHT_PX
from .figures import STATE_COLOR, ZONE_COLOR, shelf_geometry

_TEMPLATE = Path(__file__).with_name("player.html")
_ASSETS = Path(__file__).resolve().parents[2] / "assets"
_STOCK_EVENTS = ("stock_init", "stored", "replenished", "replen_out", "picked")
_OUT_EVENTS = ("picked", "replen_out")


def _r(v, n=1) -> float:
    return round(float(v), n)


class PlayerBuilder:
    def __init__(self, lay: Layout):
        self.lay = lay
        self.xy = getattr(lay, "visual_xy", lay.xy)
        self.building = bool(getattr(lay.cfg, "building_plan", False))
        self.kinds: list[str] = []
        self.infos: dict[str, int] = {}
        self.skus: dict[str, int] = {}
        self.paths: dict[tuple, int] = {}
        self.path_list: list[dict] = []
        self._sent = {"kinds": 0, "infos": 0, "skus": 0, "paths": 0}
        self._defined: set[str] = set()

    # ---- coordinates (canvas y runs downwards)
    def P(self, i) -> tuple[float, float]:
        y = self.xy[i, 1]
        return _r(self.xy[i, 0]), _r(PLAN_HEIGHT_PX - y if self.building else y)

    def _kid(self, k) -> int:
        k = str(k)
        if k not in self.kinds:
            self.kinds.append(k)
        return self.kinds.index(k)

    def _pid(self, a, b) -> int:
        key = (int(a), int(b))
        if key not in self.paths:
            pts: list[float] = []
            for n in self.lay.path(*key):
                pts += list(self.P(n))
            self.paths[key] = len(self.path_list)
            self.path_list.append({"pts": pts, "d": self.lay.names[key[1]]})
        return self.paths[key]

    # ---- static part
    def static(self, horizon: float) -> dict:
        lay, idx = self.lay, self.lay.index
        edges: list[float] = []
        for a, b in lay.graph.edges:
            edges += [*self.P(idx[a]), *self.P(idx[b])]
        zones = [{"n": n, "p": list(self.P(idx[n])), "c": ZONE_COLOR[m["zone"]]}
                 for n, m in lay.meta.items() if m["zone"] in ZONE_COLOR]
        walking = [c for n, m in lay.meta.items() if m["zone"] in ("walking", "crossaisle") for c in self.P(idx[n])]
        _, _, _, _, _, names, rects = shelf_geometry(lay)
        flat: list[float] = []
        for left, right, bottom, top in rects:
            y1, y2 = (PLAN_HEIGHT_PX - bottom, PLAN_HEIGHT_PX - top) if self.building else (bottom, top)
            flat += [_r(left), _r(min(y1, y2)), _r(right - left), _r(abs(y2 - y1))]
        name_to_rect = {n: i for i, n in enumerate(names)}
        locs: dict[str, list[int]] = {}                       # shelf locations = groups of compartments ("A1_16-3" -> "A1_16")
        for i, n in enumerate(names):
            locs.setdefault(str(n).rsplit("-", 1)[0], []).append(i)
        loc_rects: list[float] = []
        for members in locs.values():
            xs0 = [flat[4 * i] for i in members]; ys0 = [flat[4 * i + 1] for i in members]
            xs1 = [flat[4 * i] + flat[4 * i + 2] for i in members]; ys1 = [flat[4 * i + 1] + flat[4 * i + 3] for i in members]
            loc_rects += [_r(min(xs0)), _r(min(ys0)), _r(max(xs1) - min(xs0)), _r(max(ys1) - min(ys0))]
        rect_loc = [0] * len(names)
        for li, members in enumerate(locs.values()):
            for i in members:
                rect_loc[i] = li
        sub = getattr(lay, "slot_sublocation_names", {})
        plan = None
        if self.building:
            png = _ASSETS / "warehouse_layout.png"
            if not png.exists():
                png = png.with_name("warehouse_layout_sketch.png")
            if png.exists():
                plan = "data:image/png;base64," + base64.b64encode(png.read_bytes()).decode("ascii")
        return {
            "horizon": float(horizon), "plan": plan, "edges": edges, "walking": walking, "zones": zones,
            "rects": flat, "rectNames": list(names), "locRects": loc_rects, "locNames": list(locs), "rectLoc": rect_loc, "slotRect": [name_to_rect.get(sub.get(s, ""), -1) for s in range(lay.n_slots)],
            "slotVol": [_r(v) for v in lay.slot_vol],
            "slotName": [str(sub.get(s) or lay.names[int(lay.slot_node[s])]) for s in range(lay.n_slots)], "kindColor": dict(STATE_COLOR),
        }

    # ---- a block of events
    def chunk(self, ev: pd.DataFrame) -> dict:
        ev = ev.reindex(columns=COLUMNS) if len(ev) else ev
        out_w: list[dict] = []
        if len(ev):
            idx = self.lay.index
            wdef = set(ev[ev.event == "worker_defined"].worker.dropna())
            mv, ts_, te_ = (ev[ev.event == e] for e in ("move", "task_start", "task_end"))
            hs = ev[ev.event == "handling_step"]
            ws = sorted(wdef | set(mv.worker.dropna()) | set(ts_.worker.dropna()) | set(te_.worker.dropna()) | set(hs.worker.dropna()))
            for w in ws:
                g, s_, e_, h = mv[mv.worker == w], ts_[ts_.worker == w], te_[te_.worker == w], hs[hs.worker == w]
                a, b = g.node.map(idx).to_numpy(), g.node_to.map(idx).to_numpy()
                d_ = ev[(ev.event == "worker_defined") & (ev.worker == w)]
                role = str(d_["info"].iloc[0]) if len(d_) else ""
                shift = [float(d_["qty"].iloc[0]), float(d_["volume"].iloc[0])] if len(d_) and d_["qty"].notna().all() else None
                o = {"id": w, "role": role, "shift": shift, "home": list(self.P(self.lay.PACK)),
                     "mv": {"ts": [_r(x, 2) for x in g.ts], "du": [_r(x, 2) for x in g.duration.astype(float)],
                            "pid": [self._pid(x, y) for x, y in zip(a, b)]},
                     "tk": {"s": [_r(x, 2) for x in s_.ts], "e": [_r(x, 2) for x in e_.ts],
                            "k": [self._kid(x) for x in s_["info"]]},
                     "sp": {"ts": [_r(x, 2) for x in h.ts], "du": [_r(x, 2) for x in h.duration.astype(float)],
                            "i": [self.infos.setdefault(str(x), len(self.infos)) for x in h["info"]],
                            "sk": [self.skus.setdefault(str(x), len(self.skus)) for x in h.sku],
                            "q": [int(x) if x == x else 0 for x in h.qty]}}
                out_w.append(o)
            d = ev[ev.event.isin(_STOCK_EVENTS)].dropna(subset=["slot", "sku"])
            sign = np.where(d.event.isin(_OUT_EVENTS), -1.0, 1.0)
            fill = {"t": [_r(x, 2) for x in d.ts], "slot": [int(x) for x in d.slot],
                    "sku": [self.skus.setdefault(str(x), len(self.skus)) for x in d.sku],
                    "dq": [int(x) for x in d.qty.fillna(0).to_numpy(float) * sign],
                    "dv": [_r(x, 2) for x in d.volume.fillna(0).to_numpy(float) * sign]}
        else:
            fill = {"t": [], "slot": [], "sku": [], "dq": [], "dv": []}
        new = {}
        for key, seq in (("kinds", self.kinds), ("infos", list(self.infos)), ("skus", list(self.skus)), ("paths", self.path_list)):
            new[key] = seq[self._sent[key]:]
            self._sent[key] = len(seq)
        return {"w": out_w, "fill": fill, "ord": self._orders(ev), **new}

    @staticmethod
    def _orders(ev: pd.DataFrame) -> dict:
        """Order life cycle for the overview panel: a=arrived [id, ts, due, kind, [[sku, qty], ...]], r=released, p=picking [id, ts, worker],
        q=packing [id, ts, worker], k=picked, x=packed, s=shipped, c=cancelled."""
        out: dict[str, list] = {k: [] for k in "arpqkxsc"}
        if not len(ev):
            return out
        o = ev[ev.order_id.notna() & ev.event.isin(["order_arrived", "order_released", "order_picking", "order_packing", "picked_order",
                                                    "packed", "shipped", "order_cancelled"])]
        for e, ts, oid, w, info in zip(o.event, o.ts, o.order_id, o.worker, o["info"]):
            t, oid = _r(ts, 1), str(oid)
            if e == "order_arrived":
                m = dict(x.split("=", 1) for x in str(info).split(";") if "=" in x)
                lines = [[a, int(b)] for a, _, b in (x.partition(":") for x in m.get("lines", "").split("|")) if a]
                out["a"].append([oid, t, _r(float(m.get("due", 0)), 0), m.get("kind", "customer"), lines])
            elif e in ("order_picking", "order_packing"):
                out["p" if e == "order_picking" else "q"].append([oid, t, str(w)])
            else:
                out[{"order_released": "r", "picked_order": "k", "packed": "x", "shipped": "s", "order_cancelled": "c"}[e]].append([oid, t])
        return out


def build(ev: pd.DataFrame, lay: Layout, t_end: float | None = None) -> dict:
    b = PlayerBuilder(lay)
    return {"static": b.static(t_end if t_end is not None else float(ev.ts.max())), "chunk": b.chunk(ev)}


def page(data: dict, height: int = 700, live: dict | None = None) -> str:
    """Self-contained HTML. Recorded run: data = build(...). Live view: data = {"static": ..., "chunk": None}."""
    html = _TEMPLATE.read_text(encoding="utf-8")
    html = html.replace("__DATA__", json.dumps(data["static"], separators=(",", ":")))
    html = html.replace("__CHUNK__", json.dumps(data.get("chunk"), separators=(",", ":")))
    html = html.replace("__LIVE__", json.dumps(live))
    return html.replace("__HEIGHT__", str(height))
