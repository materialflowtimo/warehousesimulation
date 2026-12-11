"""Export of the simulation state in the shape of the domain model of `ware_ops_algos`
(https://github.com/kit-dsm/ware_ops_algos, BSD-3-Clause), so that its batching / routing / scheduling
algorithms can be called from a small adapter function (see warehousesim/strategies/external.py).

Nothing here imports `ware_ops_algos` (it needs Python 3.13 and gurobipy; this project runs on 3.12). The functions
return plain dicts / DataFrames with the field names of the library's domain classes:

    Order(order_id:int, due_date, order_date, order_positions[OrderPosition(order_number, article_id:int, amount,
          article_name)])
    Article(article_id, article_name, weight, volume, length, width, height, kolli_size)
    Location(x, y, article_id, amount)                    one stock location of an article
    Resource(id, capacity, speed, time_per_pick, ...)     picker
    LayoutNetwork(distance_matrix, start_node, end_node, ...)

Our ids are strings (order "O000012", SKU "SKU00042"); the library wants ints. `IdMap` translates both ways, so a
result (batches of int order ids, a route over int node ids) can be mapped back to our objects.
Field names are taken from the library's source as of 2026-12 and not yet tested against the installed package."""
from __future__ import annotations

import importlib.util

import pandas as pd

LIBRARY = "ware_ops_algos"
PYTHON_REQUIRED = "3.13"

#: algorithms the library offers (class names from its source; see docs/external_algorithms.md)
ALGORITHMS = {
    "item_assignment": ["GreedyItemAssignment", "NearestNeighborItemAssignment", "SinglePositionItemAssignment",
                        "MinMaxItemAssignment", "MinMinItemAssignment"],
    "batching": ["OrderNrFifoBatching", "FifoBatching", "DueDateBatching", "RandomBatching",
                 "ClarkAndWrightBatching", "LSBatching", "SeedBatching"],
    "routing": ["SShapeRouting", "ReturnRouting", "MidpointRouting", "LargestGapRouting", "UShapeRouting",
                "NearestNeighbourhoodRouting", "PickListRouting", "ExactTSPRoutingDistance (Gurobi)",
                "RatliffRosenthalRouting", "RatliffRosenthalScatteredRouting"],
    "scheduling": ["SPTScheduling", "LPTScheduling", "EDDScheduling", "ERDScheduling", "FIFOScheduling",
                   "MSScheduling", "MDDScheduling", "EDDThenSPTScheduling"],
}


def library_available() -> bool:
    """True if `ware_ops_algos` can be imported in this interpreter (needs Python 3.13 + gurobipy)."""
    return importlib.util.find_spec(LIBRARY) is not None


def require_library():
    """Import and return the library or raise an error that says what to do."""
    if not library_available():
        raise ImportError(
            f"'{LIBRARY}' is not installed in this environment. It needs Python {PYTHON_REQUIRED} and gurobipy "
            "(see docs/external_algorithms.md): run the adapter in a separate Python 3.13 environment, or install "
            "the library there.")
    return importlib.import_module(LIBRARY)


class IdMap:
    """Bidirectional map between our string ids and the integer ids of the library."""

    def __init__(self, ids):
        self.to_int = {x: i for i, x in enumerate(dict.fromkeys(ids))}
        self.to_str = {i: x for x, i in self.to_int.items()}


def export_orders(orders: list[dict], skus: IdMap, orders_map: IdMap | None = None) -> tuple[list[dict], IdMap]:
    """Waiting orders (our dicts: id, ts, due, lines [(sku, qty)]) -> library Order dicts."""
    om = orders_map or IdMap(o["id"] for o in orders)
    out = []
    for o in orders:
        oid = om.to_int[o["id"]]
        out.append({"order_id": oid, "due_date": float(o["due"]), "order_date": float(o["ts"]),
                    "order_positions": [{"order_number": oid, "article_id": skus.to_int[s], "amount": int(q),
                                         "article_name": s} for s, q in o["lines"]]})
    return out, om


def export_articles(sim, skus: IdMap) -> list[dict]:
    """One dict per SKU (volume in litres, dimensions in cm, weight in kg per unit)."""
    t = sim.wl.skus.set_index("sku")
    return [{"article_id": i, "article_name": s, "weight": float(t.at[s, "weight_kg"]),
             "volume": float(t.at[s, "unit_volume"]), "length": float(t.at[s, "length_cm"]),
             "width": float(t.at[s, "width_cm"]), "height": float(t.at[s, "height_cm"]), "kolli_size": 1}
            for s, i in skus.to_int.items() if s in t.index]


def export_storage(sim, skus: IdMap) -> list[dict]:
    """Current stock: one Location per (slot, SKU) with the floor-plan x/y of its shelf node (plus our node name)."""
    lay = sim.layout
    xy = getattr(lay, "visual_xy", lay.xy)
    out = []
    for sku, slots in sim.inv.sku_slots.items():
        for slot, qty in slots.items():
            node = int(lay.slot_node[slot])
            out.append({"x": float(xy[node, 0]), "y": float(xy[node, 1]), "article_id": skus.to_int[sku],
                        "amount": int(qty), "node": lay.names[node], "slot": int(slot)})
    return out


def export_layout(sim) -> dict:
    """Node distance matrix (metres, along our walking graph; index = our node index) and start/end node (PACK).
    Aisle-geometry heuristics of the library (S-shape, largest gap, midpoint, return) assume a conventional
    block layout; distance-matrix based algorithms (nearest neighbour, TSP, savings) work on any graph."""
    lay = sim.layout
    return {"distance_matrix": pd.DataFrame(lay.D, index=lay.names, columns=lay.names),
            "start_node": lay.PACK, "end_node": lay.PACK, "node_names": list(lay.names)}


def export_resources(sim) -> list[dict]:
    """Pickers: speed [m/s], seconds per pick position, cart capacity (litres of an order batch)."""
    return [{"id": i, "capacity": float(getattr(sim.sc, "cart_volume", 0.0)) or None, "speed": w.speed,
             "time_per_pick": float(sim.times.pick_base), "tour_setup_time": 0.0}
            for i, w in enumerate(w for w in sim.workers if "pick" in w.skills)]


def export_all(sim, orders: list[dict]) -> dict:
    """Everything an adapter needs in one call: {'orders','articles','storage','layout','resources','maps'}."""
    skus = IdMap(sim.wl.skus.sku)
    ords, om = export_orders(orders, skus)
    return {"orders": ords, "articles": export_articles(sim, skus), "storage": export_storage(sim, skus),
            "layout": export_layout(sim), "resources": export_resources(sim), "maps": {"skus": skus, "orders": om}}
