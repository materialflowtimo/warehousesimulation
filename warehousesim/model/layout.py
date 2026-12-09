"""Warehouse layout: two grids. The **walkway grid** (aisle nodes A{a}_{p}, cross aisles, halls) is where people
and forklifts move. The **bay grid** (B{a}_{p}{L|R}, one node per shelf bay / Fach) holds the storage slots; a bay
is a leaf that can only be entered from its access nodes on the walkway grid."""
from __future__ import annotations

import json
import math
from pathlib import Path
from functools import lru_cache

import networkx as nx
import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict


PLAN_WIDTH_PX = 3370.0
PLAN_HEIGHT_PX = 2384.0
PLAN_REFERENCE_METRES = 45.0
PLAN_REFERENCE_PIXELS = 1571.0
DEFAULT_PLAN_METRES_PER_PIXEL = PLAN_REFERENCE_METRES / PLAN_REFERENCE_PIXELS


def plan_edge_distance_m(location_map: dict | None, a: str, b: str) -> float | None:
    if not location_map:
        return None
    coordinates = location_map.get("walking_locations", {})
    point_a, point_b = coordinates.get(a), coordinates.get(b)
    if point_a is None or point_b is None:
        return None
    metres_per_pixel = float(location_map.get("plan_metres_per_pixel", DEFAULT_PLAN_METRES_PER_PIXEL))
    return math.hypot(float(point_b[0]) - float(point_a[0]),
                      float(point_b[1]) - float(point_a[1])) * metres_per_pixel


def interpolate_nodes(layout: "Layout", mapping: dict, node_names: list[str],
                     start_name: str, end_name: str,
                     start_xy: tuple[float, float], end_xy: tuple[float, float],
                     key: str) -> list[str]:
    """Interpolate a complete modeled node row between two endpoint coordinates."""
    start_pos = int(layout.meta[start_name]["pos"])
    end_pos = int(layout.meta[end_name]["pos"])
    if end_pos == start_pos:
        return []
    step = 1 if end_pos > start_pos else -1
    target_positions = set(range(start_pos, end_pos + step, step))
    targets = sorted(
        (name for name in node_names if int(layout.meta[name]["pos"]) in target_positions),
        key=lambda name: int(layout.meta[name]["pos"]), reverse=end_pos < start_pos)
    locations = mapping.setdefault(key, {})
    updated = []
    span = len(targets) - 1
    for index, name in enumerate(targets):
        fraction = index / span if span else 0.0
        locations[name] = [
            start_xy[0] + fraction * (end_xy[0] - start_xy[0]),
            start_xy[1] + fraction * (end_xy[1] - start_xy[1]),
        ]
        updated.append(name)
    return updated


class LayoutConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")   # typos in YAML must fail loudly
    aisles: int = 10
    positions: int = 25
    building_plan: bool = False
    plan_location_map: str = "assets/shelf_locations.json"
    aisle_spacing: float = 4.0       # m between aisles
    position_spacing: float = 2.5    # m between nodes along an aisle
    racking_aisles: int = 3          # first n aisles: Racking (big shelves, pallets, forklift + driver)
    racking_slots_per_bay: int = 10   # pallet positions per Racking bay (Fach)
    racking_slots_per_node: int | None = None
    shelf_slots_per_bay: dict[str, int] = {"S": 14, "M": 10}    # Shelf slots (small, manual) per bay
    shelf_slots_per_node: dict[str, int] | None = None
    shelf_sublocations_per_node: int = 2
    shelf_sublocation_dims_cm: list[tuple[float, float, float]] = [(100.0, 60.0, 66.0),
                                                                    (100.0, 60.0, 66.0)]
    bay_sides: int = 2               # bays per walkway node: 2 = left and right of the aisle, 1 = one side
    bay_offset: float = 1.2          # m from the walkway to the bay (reach distance)
    access_span: int = 0             # a bay can be reached from the walkway node in front of it and this many
                                     # neighbours along the aisle on each side (0 = only straight in front)
    slot_types: dict[str, float] = {"S": 100.0, "M": 400.0, "R": 1600.0}   # volume in litres
    slot_dims: dict[str, tuple[float, float, float]] = {      # cm, usable size of one slot
        "S": (60, 40, 40), "M": (100, 60, 66), "R": (120, 80, 160)}
    hazmat_aisles: int = 1           # last n aisles (shelf type) are hazmat-only
    oversize_nodes: int = 8          # floor-storage area for oversize goods (0 = none)
    oversize_places_per_node: int = 6
    oversize_volume: float = 24000.0  # litres per floor place
    oversize_dims: tuple[float, float, float] = (400, 200, 300)
    prod_distance: float = 150.0     # m from the Gitterbox staging to the production hand-over point


class Layout:
    """Nodes are addressed by integer index internally, by name in logs/UI."""

    def __init__(self, cfg: LayoutConfig):
        self.cfg = cfg
        g = nx.Graph()
        meta: dict[str, dict] = {}

        def add(name, x, y, zone, aisle=-1, pos=-1, area=""):
            g.add_node(name)
            meta[name] = dict(x=x, y=y, zone=zone, aisle=aisle, pos=pos, area=area)

        def edge(a, b, w=None):
            ma, mb = meta[a], meta[b]
            g.add_edge(a, b, w=w if w is not None else math.hypot(ma["x"] - mb["x"], ma["y"] - mb["y"]))

        if cfg.aisles - cfg.racking_aisles - cfg.hazmat_aisles < 1:
            raise ValueError("layout needs at least one non-hazmat shelf aisle: "
                             "aisles > racking_aisles + hazmat_aisles")
        ps, asp = cfg.position_spacing, cfg.aisle_spacing
        y_back = cfg.positions * ps + 3.0
        for a in range(cfg.aisles):
            x = a * asp
            add(f"FX{a}", x, -4.0, "crossaisle")
            add(f"BX{a}", x, y_back, "crossaisle")
            for p in range(cfg.positions):
                add(f"A{a}_{p}", x, p * ps, "aisle", a, p, "racking" if a < cfg.racking_aisles else "shelf")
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

        add("GB", width * 0.5, -28.0, "gitterbox")                      # Gitterbox staging for production orders
        edge("GB", "PACK")
        edge("GB", "OUT")
        add("PROD", width * 0.5, -46.0, "production")                   # hand-over point at the production
        edge("GB", "PROD", w=cfg.prod_distance)
        for i in range(cfg.oversize_nodes):                    # oversize area right of the returns dock
            add(f"OV{i}", width + 10.0 + 6.0 * i, -16.0, "oversize", area="oversize")
            edge("RET" if i == 0 else f"OV{i-1}", f"OV{i}")

        # --- walkway grid: all-pairs distances; then the bay grid hangs off it as leaves
        walk = list(g.nodes)
        wi = {nm: i for i, nm in enumerate(walk)}
        Dw = np.zeros((len(walk), len(walk)))
        for src, dd in nx.all_pairs_dijkstra_path_length(g, weight="w"):
            for dst, d in dd.items():
                Dw[wi[src], wi[dst]] = d
        sides = [-1, 1][: max(1, min(2, cfg.bay_sides))] if cfg.bay_sides >= 2 else [-1]
        bay_access: dict[str, list[tuple[str, float]]] = {}
        for a in range(cfg.aisles):
            for p in range(cfg.positions):
                for sd in sides:
                    nm = f"B{a}_{p}{'L' if sd < 0 else 'R'}"
                    x0 = meta[f"A{a}_{p}"]["x"]
                    add(nm, x0 + sd * cfg.bay_offset, p * ps, "storage", a, p, meta[f"A{a}_{p}"]["area"])
                    acc = []
                    for q in range(max(0, p - cfg.access_span), min(cfg.positions, p + cfg.access_span + 1)):
                        edge(f"A{a}_{q}", nm)
                        acc.append((f"A{a}_{q}", g[f"A{a}_{q}"][nm]["w"]))
                    bay_access[nm] = acc
        self.walk_graph = g.copy()                           # before the bays are added
        self.graph = g
        self.names: list[str] = list(g.nodes)                # walkway nodes first, then bays
        self.index = {n: i for i, n in enumerate(self.names)}
        self.meta = meta
        n, nw = len(self.names), len(walk)
        self.D = np.zeros((n, n))
        self.D[:nw, :nw] = Dw
        self.bay_access = {self.index[b]: [(self.index[a], w) for a, w in acc] for b, acc in bay_access.items()}
        for b, acc in self.bay_access.items():               # walkway -> bay
            col = np.min([Dw[:, a] + w for a, w in acc], axis=0)
            self.D[:nw, b] = col
            self.D[b, :nw] = col
        for b1, acc in self.bay_access.items():              # bay -> bay (always via the walkway)
            self.D[b1, nw:] = np.min([w + self.D[a, nw:] for a, w in acc], axis=0)
        np.fill_diagonal(self.D, 0.0)
        self.xy = np.array([[meta[nm]["x"], meta[nm]["y"]] for nm in self.names])
        self.aisle_of = np.array([meta[nm]["aisle"] for nm in self.names])
        self.pos_of = np.array([meta[nm]["pos"] for nm in self.names])

        node_i, vol, typ, dims, area = [], [], [], [], []
        for nm in self.names:
            m = meta[nm]
            if m["zone"] == "storage":
                racking_slots = cfg.racking_slots_per_node if cfg.racking_slots_per_node is not None else cfg.racking_slots_per_bay
                spec = ({"R": racking_slots} if m["area"] == "racking" else
                        (cfg.shelf_slots_per_node if cfg.shelf_slots_per_node is not None else cfg.shelf_slots_per_bay))
                for t, cnt in spec.items():
                    node_i += [self.index[nm]] * cnt
                    vol += [cfg.slot_types[t]] * cnt
                    typ += [t] * cnt
                    dims += [sorted(cfg.slot_dims[t], reverse=True)] * cnt
                    area += [m["area"]] * cnt
            elif m["zone"] == "oversize":
                node_i += [self.index[nm]] * cfg.oversize_places_per_node
                vol += [cfg.oversize_volume] * cfg.oversize_places_per_node
                typ += ["O"] * cfg.oversize_places_per_node
                dims += [sorted(cfg.oversize_dims, reverse=True)] * cfg.oversize_places_per_node
                area += ["oversize"] * cfg.oversize_places_per_node
        self.slot_dims = np.array(dims, dtype=float)
        self.slot_area = np.array(area)
        self.slot_oversize = self.slot_area == "oversize"
        self.slot_node = np.array(node_i, dtype=int)
        self.slot_vol = np.array(vol, dtype=float)
        self.slot_type = np.array(typ)
        self.n_slots = len(vol)
        self.slot_reserve = self.slot_area == "racking"       # racking = reserve, shelf = forward
        self.slot_hazmat = self.aisle_of[self.slot_node] >= cfg.aisles - cfg.hazmat_aisles

        location_map = None
        location_map_path = Path(__file__).resolve().parents[2] / cfg.plan_location_map
        if location_map_path.exists():
            location_map = json.loads(location_map_path.read_text(encoding="utf-8"))

        self.sublocation_categories = (location_map or {}).get("sublocation_categories", {})
        self.location_categories = (location_map or {}).get("location_categories", {})
        self.location_category_assignments = (location_map or {}).get("location_category_assignments", {})
        self.location_sublocation_overrides = (location_map or {}).get("location_sublocation_overrides", {})
        if not self.sublocation_categories:
            self.sublocation_categories = {
                "standard": {"name": "Standard", "width_cm": 100.0,
                             "length_cm": 60.0, "height_cm": 66.0}
            }
        if not self.location_categories:
            self.location_categories = {
                "standard": {"name": "Standard", "sublocations": [
                    {"category": "standard", "overrides": {}},
                    {"category": "standard", "overrides": {}},
                ]}
            }

        def resolved_sublocations(name: str) -> list[dict]:
            override = self.location_sublocation_overrides.get(name)
            if isinstance(override, list):
                resolved = []
                for item in override:
                    category_id = item.get("category", "standard")
                    category = self.sublocation_categories.get(category_id,
                        {"name": "Standard", "width_cm": 100.0,
                         "length_cm": 60.0, "height_cm": 66.0})
                    resolved.append({
                        "category": category_id,
                        "name": category.get("name", category_id),
                        "width_cm": float(item.get("width_cm", category.get("width_cm", 100.0))),
                        "length_cm": float(item.get("length_cm", category.get("length_cm", 60.0))),
                        "height_cm": float(item.get("height_cm", category.get("height_cm", 66.0))),
                    })
                return resolved

            category_id = self.location_category_assignments.get(name, "standard")
            location_category = self.location_categories.get(category_id,
                self.location_categories["standard"])
            resolved = []
            for item in location_category.get("sublocations", []):
                if isinstance(item, str):
                    item = {"category": item, "overrides": {}}
                subcategory_id = item.get("category", "standard")
                subcategory = self.sublocation_categories.get(subcategory_id,
                    {"name": "Standard", "width_cm": 100.0,
                     "length_cm": 60.0, "height_cm": 66.0})
                dim_overrides = item.get("overrides", {})
                resolved.append({
                    "category": subcategory_id,
                    "name": subcategory.get("name", subcategory_id),
                    "width_cm": float(dim_overrides.get("width_cm", subcategory.get("width_cm", 100.0))),
                    "length_cm": float(dim_overrides.get("length_cm", subcategory.get("length_cm", 60.0))),
                    "height_cm": float(dim_overrides.get("height_cm", subcategory.get("height_cm", 66.0))),
                })
            return resolved or [{"category": "standard", "name": "Standard",
                                 "width_cm": 100.0, "length_cm": 60.0, "height_cm": 66.0}]

        self.resolved_sublocations = resolved_sublocations
        slot_sublocation_ids = np.full(self.n_slots, -1, dtype=int)
        slot_sublocation_names = {}
        for nm in self.names:
            m = meta[nm]
            if m["zone"] != "storage":
                continue
            slots = np.flatnonzero(self.slot_node == self.index[nm])
            resolved = resolved_sublocations(nm)
            if len(slots):
                groups = np.array_split(slots, len(resolved))
                for sublocation_index, group in enumerate(groups, start=1):
                    for slot in group:
                        slot_sublocation_ids[int(slot)] = sublocation_index
                        slot_sublocation_names[int(slot)] = f"{nm}-{sublocation_index}"
        self.slot_sublocation_ids = slot_sublocation_ids
        self.slot_sublocation_names = slot_sublocation_names

        self.shelf_sublocations_per_node = cfg.shelf_sublocations_per_node
        self.shelf_sublocation_dims_cm = cfg.shelf_sublocation_dims_cm

        self.IN, self.PACK = self.index["IN"], self.index["PACK"]
        self.GB, self.PROD = self.index["GB"], self.index["PROD"]
        self.OUT, self.RET = self.index["OUT"], self.index["RET"]

    def dist(self, a: int, b: int) -> float:
        return float(self.D[a, b])

    def walk_node_for(self, node: int) -> int:
        """Resolve a bay storage node to a nearby walkway access node."""
        if node in self.bay_access:
            return min(self.bay_access[node], key=lambda aw: aw[1])[0]
        return node

    def access_node(self, src: int, bay: int) -> int:
        """Walkway node from which `bay` is reached fastest when coming from `src`."""
        acc = self.bay_access[bay]
        return min(acc, key=lambda aw: self.D[src, aw[0]] + aw[1])[0]

    @lru_cache(maxsize=200_000)  # noqa: B019
    def path(self, a: int, b: int) -> tuple[int, ...]:
        """Node sequence from a to b. Bays are only entered/left via an access node."""
        head, tail, s, t = (), (), a, b
        if a in self.bay_access:
            s = min(self.bay_access[a], key=lambda aw: aw[1] + self.D[aw[0], b if b not in self.bay_access else self.access_node(a, b)])[0]
            head = (a,)
        if b in self.bay_access:
            t = self.access_node(s, b)
            tail = (b,)
        if s == t:
            mid = (s,)
        else:
            mid = tuple(self.index[x] for x in nx.shortest_path(self.walk_graph, self.names[s], self.names[t], weight="w"))
        return head + mid + tail

    def nodes_df(self) -> pd.DataFrame:
        return pd.DataFrame(
            [dict(node=i, name=nm, **self.meta[nm]) for i, nm in enumerate(self.names)]
        )
