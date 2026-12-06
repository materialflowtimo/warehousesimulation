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

    def positions(self, t: float) -> pd.DataFrame:
        rows = []
        for w in self.workers:
            x, y = self._pos(w, t)
            s, e, kind = self.tasks[w]
            i = np.searchsorted(s, t, side="right") - 1
            busy = i >= 0 and (i >= len(e) or e[i] > t)
            rows.append((w, x, y, kind[i] if busy else "idle"))
        return pd.DataFrame(rows, columns=["worker", "x", "y", "state"])

    def _pos(self, w, t):
        lay = self.lay
        if w not in self.moves:
            return tuple(lay.xy[self.home[w]])
        ts, dur, a, b = self.moves[w]
        i = np.searchsorted(ts, t, side="right") - 1
        if i < 0:
            return tuple(lay.xy[a[0]])
        if t >= ts[i] + dur[i]:
            return tuple(lay.xy[b[i]])
        path = lay.path(int(a[i]), int(b[i]))
        pts = lay.xy[list(path)]
        seg = np.hypot(*np.diff(pts, axis=0).T)
        target = (t - ts[i]) / dur[i] * seg.sum()
        c = np.concatenate([[0], np.cumsum(seg)])
        k = min(np.searchsorted(c, target, side="right") - 1, len(seg) - 1)
        f = (target - c[k]) / seg[k] if seg[k] > 0 else 0
        p = pts[k] + f * (pts[k + 1] - pts[k])
        return float(p[0]), float(p[1])

    def fill(self, t: float) -> np.ndarray:
        out = np.zeros(len(self.lay.names))
        for n, (ts, cum) in self.fill_ev.items():
            i = np.searchsorted(ts, t, side="right") - 1
            if i >= 0:
                out[n] = cum[i]
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(self.cap > 0, out / self.cap, np.nan)
