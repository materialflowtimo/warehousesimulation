"""Warehouse layout: a walkable graph with zones plus storage slots attached to nodes."""
from __future__ import annotations

import math
from functools import lru_cache

import networkx as nx
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict


class LayoutConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")   # typos in YAML must fail loudly
    aisles: int = 10
    positions: int = 25
    aisle_spacing: float = 4.0       # m between aisles
    position_spacing: float = 2.5    # m between nodes along an aisle
    slot_types: dict[str, float] = {"S": 100.0, "M": 400.0, "L": 1600.0}   # volume in litres
    slots_per_node: dict[str, int] = {"S": 20, "M": 14, "L": 6}            # 40 per node
    slot_dims: dict[str, tuple[float, float, float]] = {      # cm, usable size of one slot
        "S": (60, 40, 40), "M": (100, 60, 66), "L": (120, 80, 160)}
    oversize_nodes: int = 8          # floor-storage area for oversize goods (0 = none)
    oversize_places_per_node: int = 6
    oversize_volume: float = 24000.0  # litres per floor place
    oversize_dims: tuple[float, float, float] = (400, 200, 300)
    reserve_above: float = 400.0     # slots bigger than this are 'reserve' (pallet) slots, rest 'forward' (pick)
    hazmat_aisles: int = 1           # last N aisles are hazmat-only


class Layout:
    """Nodes are addressed by integer index internally, by name in logs/UI."""

    def __init__(self, cfg: LayoutConfig):
        self.cfg = cfg
        g = nx.Graph()
        meta: dict[str, dict] = {}

        def add(name, x, y, zone, aisle=-1, pos=-1):
            g.add_node(name)
            meta[name] = dict(x=x, y=y, zone=zone, aisle=aisle, pos=pos)

        def edge(a, b):
            ma, mb = meta[a], meta[b]
            g.add_edge(a, b, w=math.hypot(ma["x"] - mb["x"], ma["y"] - mb["y"]))

        ps, asp = cfg.position_spacing, cfg.aisle_spacing
        y_back = cfg.positions * ps + 3.0
        for a in range(cfg.aisles):
            x = a * asp
            add(f"FX{a}", x, -4.0, "crossaisle")
            add(f"BX{a}", x, y_back, "crossaisle")
            for p in range(cfg.positions):
                add(f"A{a}_{p}", x, p * ps, "storage", a, p)
                if p:
                    edge(f"A{a}_{p-1}", f"A{a}_{p}")
            edge(f"FX{a}", f"A{a}_0")
            edge(f"A{a}_{cfg.positions-1}", f"BX{a}")
            if a:
                edge(f"FX{a-1}", f"FX{a}")
                edge(f"BX{a-1}", f"BX{a}")
        width = (cfg.aisles - 1) * asp
        hall = [("IN", 0.0, "inbound"), ("PACK", width * 0.35, "packing"),
                ("OUT", width * 0.65, "outbound"), ("RET", width, "returns")]
        prev = None
        for name, x, zone in hall:
            add(name, x, -16.0, zone)
            nearest = min(range(cfg.aisles), key=lambda a: abs(a * asp - x))
            edge(name, f"FX{nearest}")
            if prev:
                edge(prev, name)
            prev = name

        for i in range(cfg.oversize_nodes):                    # oversize area right of the returns dock
            add(f"OV{i}", width + 10.0 + 6.0 * i, -16.0, "oversize")
            edge("RET" if i == 0 else f"OV{i-1}", f"OV{i}")

        self.graph = g
        self.names: list[str] = list(g.nodes)
        self.index = {n: i for i, n in enumerate(self.names)}
        self.meta = meta
        n = len(self.names)
        self.D = np.zeros((n, n))
        for src, dd in nx.all_pairs_dijkstra_path_length(g, weight="w"):
            for dst, d in dd.items():
                self.D[self.index[src], self.index[dst]] = d
        self.xy = np.array([[meta[nm]["x"], meta[nm]["y"]] for nm in self.names])
        self.aisle_of = np.array([meta[nm]["aisle"] for nm in self.names])
        self.pos_of = np.array([meta[nm]["pos"] for nm in self.names])

        node_i, vol, typ, dims = [], [], [], []
        for nm in self.names:
            if meta[nm]["zone"] != "storage":
                continue
            for t, cnt in cfg.slots_per_node.items():
                node_i += [self.index[nm]] * cnt
                vol += [cfg.slot_types[t]] * cnt
                dims += [sorted(cfg.slot_dims[t], reverse=True)] * cnt
                typ += [t] * cnt
        for nm in self.names:
            if meta[nm]["zone"] == "oversize":
                node_i += [self.index[nm]] * cfg.oversize_places_per_node
                vol += [cfg.oversize_volume] * cfg.oversize_places_per_node
                typ += ["O"] * cfg.oversize_places_per_node
                dims += [sorted(cfg.oversize_dims, reverse=True)] * cfg.oversize_places_per_node
        self.slot_dims = np.array(dims, dtype=float)
        self.slot_oversize = np.array(typ) == "O"
        self.slot_node = np.array(node_i, dtype=int)
        self.slot_vol = np.array(vol, dtype=float)
        self.slot_type = np.array(typ)
        self.n_slots = len(vol)
        self.slot_reserve = self.slot_vol > cfg.reserve_above
        self.slot_hazmat = self.aisle_of[self.slot_node] >= cfg.aisles - cfg.hazmat_aisles

        self.IN, self.PACK = self.index["IN"], self.index["PACK"]
        self.OUT, self.RET = self.index["OUT"], self.index["RET"]

    def dist(self, a: int, b: int) -> float:
        return float(self.D[a, b])

    @lru_cache(maxsize=200_000)  # noqa: B019
    def path(self, a: int, b: int) -> tuple[int, ...]:
        p = nx.shortest_path(self.graph, self.names[a], self.names[b], weight="w")
        return tuple(self.index[x] for x in p)

    def nodes_df(self) -> pd.DataFrame:
        return pd.DataFrame(
            [dict(node=i, name=nm, **self.meta[nm]) for i, nm in enumerate(self.names)]
        )
