"""Reconstruct worker positions, task state and shelf fill at any time t from the event log."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..model.layout import Layout


class Replay:
    def __init__(self, ev: pd.DataFrame, layout: Layout):
        self.lay = layout
        idx = layout.index
        self.moves: dict[str, tuple] = {}
        mv = ev[ev.event == "move"]
        for w, g in mv.groupby("worker"):
            self.moves[w] = (g.ts.to_numpy(), g.duration.to_numpy(float),
                             g.node.map(idx).to_numpy(), g.node_to.map(idx).to_numpy())
        self.workers = sorted(ev[ev.event == "worker_defined"].worker)
        self.steps: dict[str, tuple] = {}                     # handling steps (what the worker does at the shelf)
        hs = ev[ev.event == "handling_step"]
        for w, g in hs.groupby("worker"):
            self.steps[w] = (g.ts.to_numpy(float), g.duration.to_numpy(float), g["info"].to_numpy(),
                             g.sku.to_numpy(), g.qty.fillna(0).to_numpy(float))
        self.home = {w: layout.PACK for w in self.workers}
        ts = ev[ev.event == "task_start"]
        te = ev[ev.event == "task_end"]
        self.tasks: dict[str, tuple] = {}
        for w in self.workers:
            s, e = ts[ts.worker == w], te[te.worker == w]
            self.tasks[w] = (s.ts.to_numpy(), e.ts.to_numpy(), s["info"].to_numpy())
        # shelf fill per storage node: +volume on stock_init/stored, -volume on picked
        d = ev[ev.event.isin(["stock_init", "stored", "replenished", "replen_out", "picked"])].copy()
        d["delta"] = np.where(d.event.isin(["picked", "replen_out"]), -1.0, 1.0) * d.volume.astype(float)
        d["n"] = d.node.map(idx)
        self.fill_ev = {n: (g.ts.to_numpy(), g.delta.cumsum().to_numpy()) for n, g in d.groupby("n")}
        cap = np.zeros(len(layout.names))
        np.add.at(cap, layout.slot_node, layout.slot_vol)
        self.cap = cap

        slot_events = ev[ev.event.isin([
            "stock_init", "stored", "replenished", "picked", "replen_out"
        ])].copy()
        slot_events = slot_events.dropna(subset=["slot", "sku"])
        slot_events["slot"] = slot_events["slot"].astype(int)
        slot_events["qty"] = slot_events["qty"].fillna(0).astype(float)
        inventory_events: dict[int, dict[str, list]] = {}
        for slot, group in slot_events.groupby("slot"):
            for sku, sku_group in group.groupby("sku"):
                delta = np.where(sku_group.event.isin(["picked", "replen_out"]), -1.0, 1.0)
                cum = np.cumsum(delta * sku_group.qty.to_numpy(float))
                inventory_events.setdefault(int(slot), {})[str(sku)] = (
                    sku_group.ts.to_numpy(float), cum
                )
        self.inventory_events = inventory_events
        # fill volume per slot (= per compartment in compartment mode)
        self.slot_fill_ev = {}
        if "volume" in slot_events:
            sv = slot_events.dropna(subset=["volume"])
            sv = sv.assign(delta=np.where(sv.event.isin(["picked", "replen_out"]), -1.0, 1.0)
                           * sv.volume.astype(float))
            self.slot_fill_ev = {int(sl): (g.ts.to_numpy(float), g.delta.cumsum().to_numpy())
                                 for sl, g in sv.groupby("slot")}

    def positions(self, t: float) -> pd.DataFrame:
        rows = []
        for w in self.workers:
            x, y = self._pos(w, t)
            s, e, kind = self.tasks[w]
            i = np.searchsorted(s, t, side="right") - 1
            busy = i >= 0 and (i >= len(e) or e[i] > t)
            state = kind[i] if busy else "idle"
            rows.append((w, x, y, state, self.activity(w, t, state)))
        return pd.DataFrame(rows, columns=["worker", "x", "y", "state", "activity"])

    def activity(self, w: str, t: float, state: str) -> str:
        """What the worker does right now (hover text): handling step with seconds, walking, or the task type."""
        if w in self.steps:
            ts, dur, info, sku, qty = self.steps[w]
            i = np.searchsorted(ts, t, side="right") - 1
            if i >= 0 and t < ts[i] + dur[i]:
                kind, name, nr = str(info[i]).split("|")
                return (f"{w}: {kind} – {name}<br>step {nr}, {dur[i]:.0f} s (still {ts[i] + dur[i] - t:.0f} s)"
                        f"<br>{sku[i]} × {qty[i]:.0f}")
        if state == "idle":
            return f"{w}: idle"
        if w in self.moves:
            mt, md, ma, mb = self.moves[w]
            i = np.searchsorted(mt, t, side="right") - 1
            if i >= 0 and t < mt[i] + md[i]:
                return f"{w}: {state} – walking to {self.lay.names[int(mb[i])]}"
        return f"{w}: {state} – at the shelf / working"

    def _pos(self, w, t):
        lay = self.lay
        xy = getattr(lay, "visual_xy", lay.xy)
        if w not in self.moves:
            return tuple(xy[self.home[w]])
        ts, dur, a, b = self.moves[w]
        i = np.searchsorted(ts, t, side="right") - 1
        if i < 0:
            return tuple(xy[a[0]])
        if t >= ts[i] + dur[i]:
            return tuple(xy[b[i]])
        path = lay.path(int(a[i]), int(b[i]))
        pts = xy[list(path)]
        seg = np.hypot(*np.diff(pts, axis=0).T)
        target = (t - ts[i]) / dur[i] * seg.sum()
        c = np.concatenate([[0], np.cumsum(seg)])
        k = min(np.searchsorted(c, target, side="right") - 1, len(seg) - 1)
        f = (target - c[k]) / seg[k] if seg[k] > 0 else 0
        p = pts[k] + f * (pts[k + 1] - pts[k])
        return float(p[0]), float(p[1])

    def slot_inventory(self, slot: int, t: float) -> dict[str, int]:
        result: dict[str, int] = {}
        for sku, (times, quantities) in self.inventory_events.get(slot, {}).items():
            i = np.searchsorted(times, t, side="right") - 1
            quantity = int(max(0, quantities[i])) if i >= 0 else 0
            if quantity > 0:
                result[sku] = quantity
        return result

    def slot_filled_volume(self, slot: int, t: float) -> float:
        times, cum = self.slot_fill_ev.get(int(slot), (None, None))
        if times is None:
            return 0.0
        i = np.searchsorted(times, t, side="right") - 1
        return float(max(0.0, cum[i])) if i >= 0 else 0.0

    def shelf_sublocation_states(self, t: float, count: int | None = None) -> list[dict]:
        storage_names = [name for name, meta in self.lay.meta.items() if meta["zone"] == "storage"]
        if not hasattr(self, "_node_slots"):
            self._node_slots = {}
            for slot, slot_node in enumerate(self.lay.slot_node):
                self._node_slots.setdefault(int(slot_node), []).append(slot)
        states = []
        for name in storage_names:
            node = self.lay.index[name]
            slots = self._node_slots.get(node, [])
            resolved = self.lay.resolved_sublocations(name) if hasattr(self.lay, "resolved_sublocations") else None
            location_count = len(resolved) if resolved else 1
            if hasattr(self.lay, "slot_sublocation_names"):
                grouped_slots = [[] for _ in range(location_count)]
                for slot in slots:
                    sublocation_name = self.lay.slot_sublocation_names.get(int(slot), "")
                    if "-" in sublocation_name:
                        sublocation_index = int(sublocation_name.rsplit("-", 1)[1])
                        if sublocation_index <= location_count:
                            grouped_slots[sublocation_index - 1].append(slot)
            else:
                grouped_slots = np.array_split(slots, location_count) if slots else [[] for _ in range(location_count)]
            for sublocation_index, sublocation_slots in enumerate(grouped_slots, start=1):
                article_quantities: dict[str, int] = {}
                for slot in sublocation_slots:
                    for sku, quantity in self.slot_inventory(int(slot), t).items():
                        article_quantities[sku] = article_quantities.get(sku, 0) + quantity
                capacity = float(sum(self.lay.slot_vol[int(sl)] for sl in sublocation_slots))
                filled = sum(self.slot_filled_volume(int(sl), t) for sl in sublocation_slots)
                primary_sku = max(article_quantities, key=article_quantities.get) if article_quantities else None
                article_count = article_quantities.get(primary_sku, 0) if primary_sku else 0
                article_quantities = {primary_sku: article_count} if primary_sku else {}
                states.append({
                    "node_name": name,
                    "id": f"{name}-{sublocation_index}",
                    "article_id": primary_sku,
                    "article_ids": sorted(article_quantities),
                    "article_count": article_count,
                    "empty": article_count == 0,
                    "fill": min(1.0, filled / capacity) if capacity > 0 else 0.0,
                    "category": resolved[sublocation_index - 1]["category"] if resolved else "standard",
                    "category_name": resolved[sublocation_index - 1]["name"] if resolved else "Standard",
                })
        return states

    def fill(self, t: float) -> np.ndarray:
        out = np.zeros(len(self.lay.names))
        for n, (ts, cum) in self.fill_ev.items():
            i = np.searchsorted(ts, t, side="right") - 1
            if i >= 0:
                out[n] = cum[i]
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(self.cap > 0, out / self.cap, np.nan)
