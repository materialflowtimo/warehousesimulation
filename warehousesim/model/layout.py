"""Warehouse layout: a walkable graph with zones plus storage slots attached to nodes."""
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
    racking_slots_per_node: int = 20  # pallet positions per node
    shelf_slots_per_node: dict[str, int] = {"S": 28, "M": 21}   # Shelves (small, manual), per node
    shelf_sublocations_per_node: int = 2
    shelf_sublocation_dims_cm: list[tuple[float, float, float]] = [(100.0, 60.0, 66.0),
                                                                    (100.0, 60.0, 66.0)]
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
        if cfg.building_plan and (cfg.aisles != 12 or cfg.positions != 22):
            raise ValueError("building-plan layout requires 12 columns and 22 positions")
        ps, asp = cfg.position_spacing, cfg.aisle_spacing
        y_back = cfg.positions * ps + 3.0
        walk_aisles = cfg.aisles // 2 if cfg.building_plan else cfg.aisles
        if cfg.building_plan:
            for aisle in range(walk_aisles):
                x = aisle * asp
                aisle_name = aisle + 1
                add(f"FX{aisle_name}", x, -4.0, "crossaisle", aisle, -1)
                add(f"BX{aisle_name}", x, y_back, "crossaisle", aisle, -1)
                previous = None
                for pos in range(cfg.positions):
                    walk = f"W{aisle + 1}_{pos + 1}"
                    add(walk, x, pos * ps, "walking", aisle, pos)
                    if previous is not None:
                        edge(previous, walk)
                    previous = walk

                    for side in range(2):
                        column = aisle * 2 + side
                        if column not in (0, cfg.aisles - 1) and pos in (6, 14):
                            continue
                        shelf = f"A{column + 1}_{pos + 1}"
                        shelf_x = x + (-asp * 0.25 if side == 0 else asp * 0.25)
                        add(shelf, shelf_x, pos * ps, "storage", aisle, pos,
                            "racking" if aisle < cfg.racking_aisles else "shelf")
                        meta[shelf]["column"] = column
                        edge(walk, shelf)

                edge(f"FX{aisle_name}", f"W{aisle_name}_1")
                edge(f"W{aisle_name}_{cfg.positions}", f"BX{aisle_name}")
                if aisle:
                    edge(f"FX{aisle_name - 1}", f"FX{aisle_name}")
                    edge(f"BX{aisle_name - 1}", f"BX{aisle_name}")
        else:
            for aisle in range(cfg.aisles):
                x = aisle * asp
                aisle_name = aisle + 1
                add(f"FX{aisle_name}", x, -4.0, "crossaisle", aisle, -1)
                add(f"BX{aisle_name}", x, y_back, "crossaisle", aisle, -1)
                previous = None
                for pos in range(cfg.positions):
                    shelf = f"A{aisle + 1}_{pos + 1}"
                    add(shelf, x, pos * ps, "storage", aisle, pos,
                        "racking" if aisle < cfg.racking_aisles else "shelf")
                    if previous is not None:
                        edge(previous, shelf)
                    previous = shelf
                edge(f"FX{aisle_name}", f"A{aisle + 1}_1")
                edge(f"A{aisle + 1}_{cfg.positions}", f"BX{aisle_name}")
                if aisle:
                    edge(f"FX{aisle_name - 1}", f"FX{aisle_name}")
                    edge(f"BX{aisle_name - 1}", f"BX{aisle_name}")
        width = (walk_aisles - 1) * asp
        hall = [("IN", 0.0, "inbound"), ("PACK", width * 0.35, "packing"),
                ("OUT", width * 0.65, "outbound"), ("RET", width, "returns")]
        prev = None
        for name, x, zone in hall:
            add(name, x, -16.0, zone)
            nearest = min(range(walk_aisles), key=lambda a: abs(a * asp - x))
            edge(name, f"FX{nearest + 1}")
            if prev:
                edge(prev, name)
            prev = name

        add("GB", width * 0.5, -28.0, "gitterbox")                      # Gitterbox staging for production orders
        edge("GB", "PACK")
        edge("GB", "OUT")
        add("PROD", width * 0.5, -46.0, "production")                   # hand-over point at the production
        edge("GB", "PROD", w=cfg.prod_distance)
        for i in range(cfg.oversize_nodes):                    # oversize area right of the returns dock
            ov_name = f"OV{i + 1}"
            add(ov_name, width + 10.0 + 6.0 * i, -16.0, "oversize", area="oversize")
            edge("RET" if i == 0 else f"OV{i}", ov_name)

        location_map = None
        location_map_path = Path(__file__).resolve().parents[2] / cfg.plan_location_map
        if cfg.building_plan and location_map_path.exists():
            location_map = json.loads(location_map_path.read_text(encoding="utf-8"))
            location_map.setdefault("plan_metres_per_pixel", DEFAULT_PLAN_METRES_PER_PIXEL)
            if location_map.get("coordinate_origin") != "bottom-left":
                for mapping_key in ("shelf_locations", "walking_locations", "zone_locations"):
                    location_map[mapping_key] = {
                        name: [float(point[0]), PLAN_HEIGHT_PX - float(point[1])]
                        for name, point in location_map.get(mapping_key, {}).items()
                    }
                location_map["coordinate_origin"] = "bottom-left"
        deleted_nodes = set((location_map or {}).get("deleted_nodes", []))
        invalid_deletions = deleted_nodes - set(meta) - set((location_map or {}).get("custom_nodes", {}))
        if invalid_deletions:
            raise ValueError(f"unknown nodes in deleted_nodes: {sorted(invalid_deletions)}")
        for name in list(deleted_nodes):
            if name in meta and meta[name]["zone"] == "walking":
                deleted_nodes.update(
                    neighbor for neighbor in g.neighbors(name)
                    if meta[neighbor]["zone"] == "storage"
                )
        g.remove_nodes_from(deleted_nodes & set(meta))
        for name in deleted_nodes & set(meta):
            meta.pop(name, None)

        active_custom_nodes = {
            node_name: spec for node_name, spec in (location_map or {}).get("custom_nodes", {}).items()
            if node_name not in deleted_nodes
        }
        for node_name, spec in active_custom_nodes.items():
            if node_name in meta:
                raise ValueError(f"custom node duplicates built-in node: {node_name}")
            if spec.get("type", "walking") != "walking":
                raise ValueError(f"only custom walking nodes are supported: {node_name}")
            point = (location_map or {}).get("walking_locations", {}).get(node_name)
            if point is None:
                raise ValueError(f"custom walking node has no coordinates: {node_name}")
            add(node_name, float(point[0]), float(point[1]), "walking", -1, -1)
        graph_edges = (location_map or {}).get("graph_edges")
        if graph_edges is not None:
            walk_edges = [edge_nodes for edge_nodes in list(g.edges)
                          if meta[edge_nodes[0]]["zone"] != "storage"
                          and meta[edge_nodes[1]]["zone"] != "storage"]
            g.remove_edges_from(walk_edges)
            for connection in graph_edges:
                a, b = connection["from"], connection["to"]
                if a in deleted_nodes or b in deleted_nodes:
                    continue
                if a not in meta or b not in meta:
                    raise ValueError(f"unknown graph nodes in edge: {a} - {b}")
                if a == b:
                    raise ValueError(f"graph edge cannot connect a node to itself: {a}")
                if meta[a]["zone"] == "storage" or meta[b]["zone"] == "storage":
                    raise ValueError("shelf access edges cannot be edited in graph_edges")
                calculated = plan_edge_distance_m(location_map, a, b)
                edge(a, b, calculated if calculated is not None else
                     (float(connection["distance_m"]) if connection.get("distance_m") is not None else None))
            if not nx.is_connected(g):
                raise ValueError("graph_edges must keep all warehouse nodes connected")

        if active_custom_nodes and graph_edges is None:
            raise ValueError("custom walking nodes require graph_edges")

        graph_overrides = (location_map or {}).get("graph_overrides", {})
        for connection in graph_overrides.get("removed", []):
            a, b = connection["from"], connection["to"]
            if a in deleted_nodes or b in deleted_nodes:
                continue
            if a not in meta or b not in meta:
                raise ValueError(f"unknown graph nodes in removed edge: {a} - {b}")
            if meta[a]["zone"] == "storage" or meta[b]["zone"] == "storage":
                raise ValueError("shelf access edges cannot be removed")
            g.remove_edge(a, b) if g.has_edge(a, b) else None
        for connection in graph_overrides.get("added", []):
            a, b = connection["from"], connection["to"]
            if a in deleted_nodes or b in deleted_nodes:
                continue
            if a not in meta or b not in meta:
                raise ValueError(f"unknown graph nodes in added edge: {a} - {b}")
            if a == b:
                raise ValueError(f"graph edge cannot connect a node to itself: {a}")
            if meta[a]["zone"] == "storage" or meta[b]["zone"] == "storage":
                raise ValueError("custom edges must connect walkable nodes")
            calculated = plan_edge_distance_m(location_map, a, b)
            weight = connection.get("distance_m")
            edge(a, b, calculated if calculated is not None else
                 (float(weight) if weight is not None else None))

        for a, b in g.edges:
            calculated = plan_edge_distance_m(location_map, a, b)
            if calculated is not None:
                g[a][b]["w"] = calculated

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
        self.visual_xy = self.xy.copy()
        self.storage_visual_xy = self.xy.copy()
        zone_locations = (location_map or {}).get("zone_locations", {})
        for i, nm in enumerate(self.names):
            if nm in zone_locations:
                x, y = zone_locations[nm]
                self.visual_xy[i] = (float(x), float(y))
        expected_shelves = {nm for nm, m in meta.items() if m["zone"] == "storage"}
        expected_walkers = {nm for nm, m in meta.items() if m["zone"] in ("walking", "crossaisle")}
        shelf_locations = (location_map or {}).get("shelf_locations", {})
        walking_locations = (location_map or {}).get("walking_locations", {})
        self.plan_location_map_loaded = (
            expected_shelves <= shelf_locations.keys() and expected_walkers <= walking_locations.keys())

        if cfg.building_plan and self.plan_location_map_loaded:
            for i, nm in enumerate(self.names):
                m = meta[nm]
                if m["zone"] == "storage" and nm in shelf_locations:
                    x, y = shelf_locations[nm]
                    self.visual_xy[i] = (float(x), float(y))
                    self.storage_visual_xy[i] = (float(x), float(y))
                elif m["zone"] == "walking" and nm in walking_locations:
                    x, y = walking_locations[nm]
                    self.visual_xy[i] = (float(x), float(y))
                elif m["zone"] == "crossaisle" and nm in walking_locations:
                    x, y = walking_locations[nm]
                    self.visual_xy[i] = (float(x), float(y))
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

        storage_names = [nm for nm, m in meta.items() if m["zone"] == "storage"]
        for name in storage_names:
            self.location_category_assignments.setdefault(name, "standard")

        def resolved_sublocations(name: str) -> list[dict]:
            overrides = self.location_sublocation_overrides.get(name)
            if isinstance(overrides, list):
                resolved = []
                for item in overrides:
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
                category_id = item.get("category", "standard")
                category = self.sublocation_categories.get(category_id,
                    {"name": "Standard", "width_cm": 100.0,
                     "length_cm": 60.0, "height_cm": 66.0})
                overrides = item.get("overrides", {})
                resolved.append({
                    "category": category_id,
                    "name": category.get("name", category_id),
                    "width_cm": float(overrides.get("width_cm", category.get("width_cm", 100.0))),
                    "length_cm": float(overrides.get("length_cm", category.get("length_cm", 60.0))),
                    "height_cm": float(overrides.get("height_cm", category.get("height_cm", 66.0))),
                })
            return resolved or [{
                "category": "standard", "name": "Standard",
                "width_cm": 100.0, "length_cm": 60.0, "height_cm": 66.0,
            }]

        self.resolved_sublocations = resolved_sublocations

        self.aisle_of = np.array([meta[nm]["aisle"] for nm in self.names])
        self.pos_of = np.array([meta[nm]["pos"] for nm in self.names])

        node_i, vol, typ, dims, area = [], [], [], [], []
        for nm in self.names:
            m = meta[nm]
            if m["zone"] == "storage":
                spec = ({"R": cfg.racking_slots_per_node} if m["area"] == "racking" else cfg.shelf_slots_per_node)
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
        self.slot_visual_xy = self.storage_visual_xy[self.slot_node].copy()
        self.slot_vol = np.array(vol, dtype=float)
        self.slot_type = np.array(typ)
        self.n_slots = len(vol)

        slot_sublocation_ids = np.full(self.n_slots, -1, dtype=int)
        slot_sublocation_names = {}
        for nm in self.names:
            m = meta[nm]
            if m["zone"] != "storage":
                continue
            slots = np.flatnonzero(self.slot_node == self.index[nm])
            count = len(self.resolved_sublocations(nm))
            if len(slots):
                groups = np.array_split(slots, count)
                for sublocation_index, group in enumerate(groups, start=1):
                    for slot in group:
                        slot_sublocation_ids[int(slot)] = sublocation_index
                        slot_sublocation_names[int(slot)] = f"{nm}-{sublocation_index}"
        self.slot_sublocation_ids = slot_sublocation_ids
        self.slot_sublocation_names = slot_sublocation_names
        self.slot_reserve = self.slot_area == "racking"       # racking = reserve, shelf = forward
        self.slot_hazmat = self.aisle_of[self.slot_node] >= cfg.aisles - cfg.hazmat_aisles
        self.shelf_sublocations_per_node = cfg.shelf_sublocations_per_node
        self.shelf_sublocation_dims_cm = cfg.shelf_sublocation_dims_cm

        self.walk_node_by_storage = np.full(n, -1, dtype=int)
        for nm in self.names:
            m = meta[nm]
            if m["zone"] == "storage" and m["aisle"] >= 0:
                storage_node = self.index[nm]
                aisle = m["aisle"]
                if cfg.building_plan:
                    self.walk_node_by_storage[storage_node] = self.index[f"W{aisle + 1}_{m['pos'] + 1}"]
                else:
                    candidates = [self.index[f"FX{aisle + 1}"], self.index[f"BX{aisle + 1}"]]
                    self.walk_node_by_storage[storage_node] = min(
                        candidates, key=lambda node: self.D[node, storage_node])

        self.IN, self.PACK = self.index["IN"], self.index["PACK"]
        self.GB, self.PROD = self.index["GB"], self.index["PROD"]
        self.OUT, self.RET = self.index["OUT"], self.index["RET"]

    def walk_node_for(self, node: int) -> int:
        """Resolve a storage location to the nearest worker-walkable aisle node."""
        access = int(self.walk_node_by_storage[node])
        return access if access >= 0 else int(node)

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
