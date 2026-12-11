"""Warehouse layout: two grids.

* **Walkway grid** (zone `walking`): nodes `W{aisle}_{row}` plus cross aisles `FX{aisle}` / `BX{aisle}` and the halls
  (IN, PACK, OUT, RET, GB, PROD, OV*). People and forklifts move here.
* **Bay grid** (zone `storage`): one node `A{column}_{row}` per shelf bay (Fach), two columns per walking aisle (left /
  right). A bay is a leaf: it can only be entered from its access nodes on the walkway grid.

Naming follows `assets/shelf_locations.json` (1-based). In `building_plan` mode the structure is the real plan
(12 shelf columns = 6 walking aisles x 22 rows, gaps in rows 7 and 15 for the inner columns) and the JSON supplies
floor-plan coordinates (`visual_xy`) and edge lengths; `deleted_nodes`, `custom_nodes`, `graph_edges` and
`graph_overrides` from the JSON are honoured for the walking graph."""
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
    aisles: int = 10                 # walking aisles (each has a shelf column left and right); in building_plan mode:
                                     # shelf COLUMNS of the plan (12 -> 6 walking aisles)
    positions: int = 25              # rows along an aisle
    building_plan: bool = False      # use the floor plan structure + coordinates from plan_location_map
    plan_location_map: str = "assets/shelf_locations.json"
    aisle_spacing: float = 4.0       # m between aisles
    position_spacing: float = 2.5    # m between nodes along an aisle
    racking_aisles: int = 3          # first n aisles: Racking (big shelves, pallets, forklift + driver)
    racking_slots_per_bay: int = 10   # pallet positions per Racking bay (Fach)
    racking_slots_per_node: int | None = None
    shelf_slots_per_bay: dict[str, int] = {"S": 14, "M": 10}    # Shelf slots (small, manual) per bay
    shelf_slots_per_node: dict[str, int] | None = None
    compartment_slots: bool = False  # shelf nodes get one storage slot (= one SKU) per compartment (Fach) of their
                                     # node type (JSON: location_categories / location_category_assignments)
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
    oversize_places_per_node: int = 14   # one SKU per place, so enough places for all oversize SKUs
    oversize_volume: float = 24000.0  # litres per floor place
    oversize_dims: tuple[float, float, float] = (400, 200, 300)
    prod_distance: float = 150.0     # m from the Gitterbox staging to the production hand-over point
    pallet_rows: int = 0             # pallet-rack rows (0..8): A13, A14, ... left of the shelf columns; two rows share one walking aisle
    pallet_positions: int = 22       # rack bays per pallet row
    pallet_levels: int = 5           # pallet places on top of each other per bay (level 1 = floor)
    pallet_dims_cm: tuple[float, float, float] = (120.0, 80.0, 150.0)   # usable size of one pallet place (Euro pallet + load)
    pallet_axis_gap_px: float = 72.0   # plan: distance of the pallet axis to the leftmost shelf column [pixels]
    pallet_aisle_gap_px: float = 20.0  # plan: extra space between two pallet aisles (on top of the two rows) [pixels]
    pallet_bay_px: float = 28.0        # plan: distance of a pallet row to its axis [pixels]


PLAN_GAP_POSITIONS = (6, 14)     # 0-based rows without bays in the inner shelf columns of the building plan
WALK_ZONES = ("walking", "crossaisle")


class Layout:
    """Nodes are addressed by integer index internally, by name in logs/UI."""

    def __init__(self, cfg: LayoutConfig):
        self.cfg = cfg
        plan = cfg.building_plan
        walk_n = cfg.aisles // 2 if plan else cfg.aisles
        self.walk_aisles = walk_n
        pal_n = min(8, max(0, cfg.pallet_rows))
        if walk_n - cfg.racking_aisles - cfg.hazmat_aisles < 1:
            raise ValueError("layout needs at least one non-hazmat shelf aisle: "
                             "walking aisles > racking_aisles + hazmat_aisles")
        g = nx.Graph()
        meta: dict[str, dict] = {}

        def add(name, x, y, zone, aisle=-1, pos=-1, area="", **extra):
            g.add_node(name)
            meta[name] = dict(x=x, y=y, zone=zone, aisle=aisle, pos=pos, area=area, **extra)

        def edge(a, b, w=None):
            ma, mb = meta[a], meta[b]
            g.add_edge(a, b, w=w if w is not None else math.hypot(ma["x"] - mb["x"], ma["y"] - mb["y"]))

        # ---- floor-plan coordinates (optional)
        location_map = None
        path_ = Path(__file__).resolve().parents[2] / cfg.plan_location_map
        if plan and path_.exists():
            location_map = json.loads(path_.read_text(encoding="utf-8"))
            location_map.setdefault("plan_metres_per_pixel", DEFAULT_PLAN_METRES_PER_PIXEL)
            if location_map.get("coordinate_origin") != "bottom-left":
                for key in ("shelf_locations", "walking_locations", "zone_locations"):
                    location_map[key] = {n: [float(p[0]), PLAN_HEIGHT_PX - float(p[1])]
                                         for n, p in location_map.get(key, {}).items()}
                location_map["coordinate_origin"] = "bottom-left"
        lm = location_map or {}
        shelf_locations = lm.get("shelf_locations", {})
        walking_locations = lm.get("walking_locations", {})
        zone_locations = lm.get("zone_locations", {})

        # ---- walkway grid
        ps, asp = cfg.position_spacing, cfg.aisle_spacing
        y_back = cfg.positions * ps + 3.0
        for a in range(walk_n):
            x = a * asp
            add(f"FX{a + 1}", x, -4.0, "crossaisle", -1, -1)
            add(f"BX{a + 1}", x, y_back, "crossaisle", -1, -1)
            for p in range(cfg.positions):
                add(f"W{a + 1}_{p + 1}", x, p * ps, "walking", a, p,
                    "racking" if a < cfg.racking_aisles else "shelf")
                if p:
                    edge(f"W{a + 1}_{p}", f"W{a + 1}_{p + 1}")
            edge(f"FX{a + 1}", f"W{a + 1}_1")
            edge(f"W{a + 1}_{cfg.positions}", f"BX{a + 1}")
            if a:
                edge(f"FX{a}", f"FX{a + 1}")
                edge(f"BX{a}", f"BX{a + 1}")
        width = (walk_n - 1) * asp
        hall = [("IN", 0.0, "inbound"), ("PACK", width * 0.35, "packing"),
                ("OUT", width * 0.65, "outbound"), ("RET", width, "returns")]
        prev = None
        for name, x, zone in hall:
            add(name, x, -16.0, zone)
            nearest = min(range(walk_n), key=lambda a: abs(a * asp - x))
            edge(name, f"FX{nearest + 1}")
            if prev:
                edge(prev, name)
            prev = name
        add("GB", width * 0.5, -28.0, "gitterbox")                      # Gitterbox staging for production orders
        edge("GB", "PACK")
        edge("GB", "OUT")
        add("PROD", width * 0.5, -46.0, "production")                   # hand-over point at the production
        edge("GB", "PROD", w=cfg.prod_distance)
        for i in range(cfg.oversize_nodes):                             # oversize area right of the returns dock
            add(f"OV{i + 1}", width + 10.0 + 6.0 * i, -16.0, "oversize", area="oversize")
            edge("RET" if i == 0 else f"OV{i}", f"OV{i + 1}")

        # ---- planned bays (names/columns), before any edits
        sides = (0, 1) if cfg.bay_sides >= 2 else (0,)
        bay_spec: dict[str, tuple[int, int, int, int]] = {}             # name -> (walk aisle, row, column, side)
        for a in range(walk_n):
            for side in sides:
                col = 2 * a + side
                for p in range(cfg.positions):
                    if plan and col not in (0, 2 * walk_n - 1) and p in PLAN_GAP_POSITIONS:
                        continue
                    bay_spec[f"A{col + 1}_{p + 1}"] = (a, p, col, side)

        # ---- edits from the JSON (calibration tool): deleted nodes, custom nodes, replaced / patched edges
        custom = lm.get("custom_nodes", {})
        deleted = set(lm.get("deleted_nodes", []))
        unknown = deleted - set(meta) - set(bay_spec) - set(custom)
        if unknown:
            raise ValueError(f"unknown nodes in deleted_nodes: {sorted(unknown)}")
        g.remove_nodes_from(deleted & set(g.nodes))
        for n in deleted & set(meta):
            meta.pop(n)
        for node_name in custom:
            if node_name in deleted:
                continue
            if node_name in meta or node_name in bay_spec:
                raise ValueError(f"custom node duplicates built-in node: {node_name}")
            if custom[node_name].get("type", "walking") != "walking":
                raise ValueError(f"only custom walking nodes are supported: {node_name}")
            pt = walking_locations.get(node_name)
            if pt is None:
                raise ValueError(f"custom walking node has no coordinates: {node_name}")
            add(node_name, float(pt[0]), float(pt[1]), "walking", -1, -1)
        graph_edges = lm.get("graph_edges")
        if custom and graph_edges is None:
            raise ValueError("custom walking nodes require graph_edges")

        def check_pair(a, b, what):
            if a not in meta or b not in meta:
                raise ValueError(f"unknown graph nodes in {what}: {a} - {b}")
            if a == b:
                raise ValueError(f"graph edge cannot connect a node to itself: {a}")

        def plan_w(a, b):
            return plan_edge_distance_m({**lm, "walking_locations": {**shelf_locations, **walking_locations}}, a, b)

        if graph_edges is not None:
            g.remove_edges_from(list(g.edges))
            for c in graph_edges:
                a, b = c["from"], c["to"]
                if a in deleted or b in deleted:
                    continue
                check_pair(a, b, "edge")
                w = plan_w(a, b)
                edge(a, b, w if w is not None else (float(c["distance_m"]) if c.get("distance_m") is not None else None))
            if not nx.is_connected(g):
                raise ValueError("graph_edges must keep all warehouse nodes connected")
        ov = lm.get("graph_overrides", {})
        for c in ov.get("removed", []):
            a, b = c["from"], c["to"]
            if a in deleted or b in deleted:
                continue
            check_pair(a, b, "removed edge")
            if g.has_edge(a, b):
                g.remove_edge(a, b)
        for c in ov.get("added", []):
            a, b = c["from"], c["to"]
            if a in deleted or b in deleted:
                continue
            check_pair(a, b, "added edge")
            w = plan_w(a, b)
            edge(a, b, w if w is not None else (float(c["distance_m"]) if c.get("distance_m") is not None else None))
        for a, b in g.edges:
            w = plan_w(a, b)
            if w is not None:
                g[a][b]["w"] = w

        # ---- pallet-rack area: own walking axis left of the shelf columns (rows A13 / A14), forklift station at the top
        self.pallet_px: dict[str, tuple[float, float]] = {}
        self.pallet_rows_n = pal_n
        if pal_n:
            n_ax = (pal_n + 1) // 2                           # every pallet aisle serves two rows (right / left of its axis)
            self.walk_aisles = walk_n + n_ax
            mpp = float(lm.get("plan_metres_per_pixel", DEFAULT_PLAN_METRES_PER_PIXEL))
            y_first = walking_locations.get("W1_1")
            y_last = walking_locations.get(f"W1_{cfg.positions}")
            use_px = bool(plan and shelf_locations and y_first and y_last)
            npp = cfg.pallet_positions
            px: dict[str, tuple[float, float]] = {}
            x_axis0 = (min(v[0] for v in shelf_locations.values()) - cfg.pallet_axis_gap_px) if use_px else 0.0
            pitch = 2 * cfg.pallet_bay_px + cfg.pallet_aisle_gap_px
            for k in range(n_ax):
                pa = walk_n + k
                pal_axis = [(f"W{pa + 1}_{p + 1}", p) for p in range(npp)]
                if use_px:
                    x_axis = x_axis0 - k * pitch
                    for nm_, p in pal_axis:
                        px[nm_] = (x_axis, y_first[1] + (y_last[1] - y_first[1]) * (p / max(1, npp - 1)))
                    px[f"FX{pa + 1}"] = (x_axis, walking_locations.get(f"FX{walk_n}", [0, y_first[1] + 16])[1])
                    px[f"BX{pa + 1}"] = (x_axis, walking_locations.get(f"BX{walk_n}", [0, y_last[1] - 30])[1])
                    if k == 0:
                        px["FK"] = (x_axis, zone_locations.get("IN", [0, px[f"FX{pa + 1}"][1] + 56])[1])
                    for side in (0, 1):
                        if 2 * k + side < pal_n:
                            for nm_, p in pal_axis:
                                px[f"A{2 * walk_n + 2 * k + side + 1}_{p + 1}"] = (
                                    x_axis + (1 if side == 0 else -1) * cfg.pallet_bay_px, px[nm_][1])
                xa, ya = pa * asp, -4.0
                add(f"FX{pa + 1}", xa, ya, "crossaisle", -1, -1)
                add(f"BX{pa + 1}", xa, npp * ps + 3.0, "crossaisle", -1, -1)
                for nm_, p in pal_axis:
                    add(nm_, xa, p * ps, "walking", pa, p, "pallet")
                    if p:
                        edge(f"W{pa + 1}_{p}", nm_)
                edge(f"FX{pa + 1}", f"W{pa + 1}_1")
                edge(f"W{pa + 1}_{npp}", f"BX{pa + 1}")
                if k == 0:
                    add("FK", xa, -16.0, "forklift")                # the forklift stands here (top of the hall)
                    edge("FK", f"FX{pa + 1}")
                for other in (f"FX{pa}", f"BX{pa}"):               # connect to the neighbouring aisle (shelf area for k == 0)
                    if other in meta:
                        edge(other, f"{other[:2]}{pa + 1}")
                for side in (0, 1):
                    if 2 * k + side < pal_n:
                        for _, p in pal_axis:
                            bay_spec[f"A{2 * walk_n + 2 * k + side + 1}_{p + 1}"] = (pa, p, 2 * walk_n + 2 * k + side, side)
            self.pallet_px = px
            if use_px:                                           # distances from the plan (metres per pixel)
                for a_, b_ in list(g.edges):
                    if a_ in px or b_ in px:
                        pa_ = px.get(a_) or tuple(walking_locations.get(a_) or zone_locations.get(a_) or ())
                        pb_ = px.get(b_) or tuple(walking_locations.get(b_) or zone_locations.get(b_) or ())
                        if len(pa_) == 2 and len(pb_) == 2:
                            g[a_][b_]["w"] = math.hypot(pa_[0] - pb_[0], pa_[1] - pb_[1]) * mpp

        # ---- walkway distances, then the bay grid hangs off it as leaves
        walk = list(g.nodes)
        wi = {nm: i for i, nm in enumerate(walk)}
        Dw = np.zeros((len(walk), len(walk)))
        for src, dd in nx.all_pairs_dijkstra_path_length(g, weight="w"):
            for dst, d in dd.items():
                Dw[wi[src], wi[dst]] = d
        self.walk_graph = g.copy()
        bay_access: dict[str, list[tuple[str, float]]] = {}
        for nm, (a, p, col, side) in bay_spec.items():
            if nm in deleted:
                continue
            n_rows = cfg.pallet_positions if a >= walk_n else cfg.positions
            span = 0 if a >= walk_n else cfg.access_span
            acc_nodes = [f"W{a + 1}_{q + 1}" for q in range(max(0, p - span), min(n_rows, p + span + 1))]
            acc_nodes = [n for n in acc_nodes if n in meta]
            if not acc_nodes:                       # every access node deleted -> the bay is unreachable
                continue
            x0 = meta[f"W{a + 1}_{p + 1}"]["x"] if f"W{a + 1}_{p + 1}" in meta else a * asp
            add(nm, x0 + (1 if side else -1) * cfg.bay_offset, p * ps, "storage", a, p,
                "pallet" if a >= walk_n else "racking" if a < cfg.racking_aisles else "shelf", column=col)
            acc = []
            for n in acc_nodes:
                w = plan_w(nm, n)
                edge(nm, n, w)
                acc.append((n, g[nm][n]["w"]))
            bay_access[nm] = acc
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

        # ---- floor-plan (pixel) coordinates for drawing
        self.visual_xy = self.xy.copy()
        self.storage_visual_xy = self.xy.copy()
        expected_shelves = {nm for nm, m in meta.items() if m["zone"] == "storage" and nm not in self.pallet_px}
        expected_walkers = {nm for nm, m in meta.items() if m["zone"] in WALK_ZONES and nm not in self.pallet_px}
        self.plan_location_map_loaded = bool(plan and expected_shelves <= shelf_locations.keys()
                                             and expected_walkers <= walking_locations.keys())
        if plan and self.plan_location_map_loaded:
            for i, nm in enumerate(self.names):
                m = meta[nm]
                src = (shelf_locations if m["zone"] == "storage" else
                       walking_locations if m["zone"] in WALK_ZONES else zone_locations)
                if nm in src:
                    self.visual_xy[i] = tuple(map(float, src[nm]))
                    if m["zone"] == "storage":
                        self.storage_visual_xy[i] = self.visual_xy[i]
            for nm, pt in self.pallet_px.items():            # pallet area: generated plan coordinates
                if nm in self.index:
                    self.visual_xy[self.index[nm]] = pt
                    if meta[nm]["zone"] == "storage":
                        self.storage_visual_xy[self.index[nm]] = pt
            if "RET" in self.index:                          # oversize places: a row right of the returns dock
                rx, ry = self.visual_xy[self.index["RET"]]
                for k in range(cfg.oversize_nodes):
                    self.visual_xy[self.index[f"OV{k + 1}"]] = (rx + 40.0 * (k + 1), ry)

        # ---- sublocations (categories from the JSON)
        self.sublocation_categories = lm.get("sublocation_categories", {})
        self.location_categories = lm.get("location_categories", {})
        self.location_category_assignments = lm.get("location_category_assignments", {})
        self.location_sublocation_overrides = lm.get("location_sublocation_overrides", {})
        std = {"name": "Standard", "width_cm": 100.0, "length_cm": 60.0, "height_cm": 66.0}
        if not self.sublocation_categories:
            self.sublocation_categories = {"standard": dict(std)}
        if "standard" not in self.location_categories:     # default type for nodes without assignment: ONE compartment
            self.location_categories["standard"] = {"name": "Standard", "sublocations": [
                {"category": next(iter(self.sublocation_categories)), "overrides": {}}]}

        def dims_of(category_id, item):
            c = self.sublocation_categories.get(category_id, std)
            return {"category": category_id, "name": c.get("name", category_id),
                    "width_cm": float(item.get("width_cm", c.get("width_cm", 100.0))),
                    "length_cm": float(item.get("length_cm", c.get("length_cm", 60.0))),
                    "height_cm": float(item.get("height_cm", c.get("height_cm", 66.0)))}

        def resolved_sublocations(name: str) -> list[dict]:
            if meta.get(name, {}).get("area") == "pallet":              # one rack bay = pallet places on top of each other
                w_, l_, h_ = cfg.pallet_dims_cm
                return [{"category": "pallet", "name": f"Pallet level {k}", "width_cm": w_, "length_cm": l_, "height_cm": h_}
                        for k in range(1, cfg.pallet_levels + 1)]
            override = self.location_sublocation_overrides.get(name)
            if isinstance(override, list):
                return [dims_of(i.get("category", "standard"), i) for i in override]
            lc = self.location_categories.get(self.location_category_assignments.get(name, "standard"),
                                              self.location_categories["standard"])
            out = []
            for item in lc.get("sublocations", []):
                if isinstance(item, str):
                    item = {"category": item, "overrides": {}}
                out.append(dims_of(item.get("category", "standard"), item.get("overrides", {})))
            return out or [dict(std, category="standard")]

        self.resolved_sublocations = resolved_sublocations

        # ---- storage slots hang off the bay (or oversize) nodes
        node_i, vol, typ, dims, area = [], [], [], [], []
        compartment_of: dict[int, tuple[str, int]] = {}
        level_of: dict[int, int] = {}
        racking_slots = (cfg.racking_slots_per_node if cfg.racking_slots_per_node is not None
                         else cfg.racking_slots_per_bay)
        shelf_slots = (cfg.shelf_slots_per_node if cfg.shelf_slots_per_node is not None
                       else cfg.shelf_slots_per_bay)
        for nm in self.names:
            m = meta[nm]
            if m["zone"] == "storage" and cfg.compartment_slots and m["area"] == "shelf":
                for k, sub in enumerate(resolved_sublocations(nm), start=1):   # one slot per compartment
                    w, l, h = sub["width_cm"], sub["length_cm"], sub["height_cm"]
                    compartment_of[len(node_i)] = (nm, k)
                    node_i.append(self.index[nm])
                    vol.append(w * l * h / 1000.0)
                    typ.append(sub["category"])
                    dims.append(sorted((w, l, h), reverse=True))
                    area.append("shelf")
            elif m["zone"] == "storage" and m["area"] == "pallet":
                pd_ = sorted(cfg.pallet_dims_cm, reverse=True)
                for k in range(1, cfg.pallet_levels + 1):              # one pallet place per level
                    level_of[len(node_i)] = k
                    node_i.append(self.index[nm])
                    vol.append(float(np.prod(cfg.pallet_dims_cm)) / 1000.0)
                    typ.append("P")
                    dims.append(pd_)
                    area.append("pallet")
            elif m["zone"] == "storage":
                spec = {"R": racking_slots} if m["area"] == "racking" else shelf_slots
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
        self.slot_dims = np.array(dims, dtype=float).reshape(-1, 3)
        self.slot_area = np.array(area)
        self.slot_oversize = self.slot_area == "oversize"
        self.slot_node = np.array(node_i, dtype=int)
        self.slot_vol = np.array(vol, dtype=float)
        self.slot_type = np.array(typ)
        self.n_slots = len(vol)
        self.slot_reserve = np.isin(self.slot_area, ("racking", "pallet"))   # racking / pallet rack = reserve, shelf = forward
        self.slot_hazmat = ((self.aisle_of[self.slot_node] >= walk_n - cfg.hazmat_aisles) & ~self.slot_oversize
                            & (self.slot_area != "pallet"))
        self.slot_level = np.array([level_of.get(i, 0) for i in range(self.n_slots)], dtype=int)   # pallet level (1 = floor)
        self.has_pallets = bool((self.slot_area == "pallet").any())

        self.slot_sublocation_ids = np.full(self.n_slots, -1, dtype=int)
        self.slot_sublocation_names = {}
        for nm in self.names:
            if meta[nm]["zone"] != "storage":
                continue
            slots = np.flatnonzero(self.slot_node == self.index[nm])
            resolved = resolved_sublocations(nm)
            if meta[nm]["area"] == "pallet":
                for sl in slots:
                    self.slot_sublocation_ids[int(sl)] = level_of[int(sl)]
                    self.slot_sublocation_names[int(sl)] = f"{nm}-{level_of[int(sl)]}"
            elif compartment_of and any(int(sl) in compartment_of for sl in slots):
                for sl in slots:
                    node_name, k = compartment_of[int(sl)]
                    self.slot_sublocation_ids[int(sl)] = k
                    self.slot_sublocation_names[int(sl)] = f"{node_name}-{k}"
            elif len(slots):
                for k, grp in enumerate(np.array_split(slots, len(resolved)), start=1):
                    for slot in grp:
                        self.slot_sublocation_ids[int(slot)] = k
                        self.slot_sublocation_names[int(slot)] = f"{nm}-{k}"
        self.shelf_sublocations_per_node = cfg.shelf_sublocations_per_node
        self.shelf_sublocation_dims_cm = cfg.shelf_sublocation_dims_cm

        self.IN, self.PACK = self.index["IN"], self.index["PACK"]
        self.GB, self.PROD = self.index["GB"], self.index["PROD"]
        self.OUT, self.RET = self.index["OUT"], self.index["RET"]
        self.FK = self.index.get("FK")                       # forklift station (pallet area only)

    def dist(self, a: int, b: int) -> float:
        return float(self.D[a, b])

    def walk_node_for(self, node: int) -> int:
        """Walkway access node of a bay (the nearest one); other nodes are returned unchanged."""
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
            tgt = b if b not in self.bay_access else self.access_node(a, b)
            s = min(self.bay_access[a], key=lambda aw: aw[1] + self.D[aw[0], tgt])[0]
            head = (a,)
        if b in self.bay_access:
            t = self.access_node(s, b)
            tail = (b,)
        mid = (s,) if s == t else tuple(
            self.index[x] for x in nx.shortest_path(self.walk_graph, self.names[s], self.names[t], weight="w"))
        return head + mid + tail

    def nodes_df(self) -> pd.DataFrame:
        return pd.DataFrame([dict(node=i, name=nm, **self.meta[nm]) for i, nm in enumerate(self.names)])
