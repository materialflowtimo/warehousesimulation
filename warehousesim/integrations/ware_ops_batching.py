"""Order batching with `ware_ops_algos` (Python 3.13 + library), usable as a batch method of the pick list:

    release: {name: pick_list, batch_size: 4, batch_method: "ware_ops", batch_params: {algorithm: seed, ...}}

algorithm:   fifo | due_date | random | seed | clark_wright
seed:        most_positions | fewest_positions | closest_to_depot | random          (algorithm seed)
similarity:  shared_articles | min_distance                                           (algorithm seed)
routing:     s_shape | return | midpoint | largest_gap | nearest_neighbour | u_shape  (algorithm clark_wright: tour
             length used to rate a merge; its tours start/end at the packing area)

A batch holds at most `batch_size` orders (one cart position per order). Every order line is located at the
nearest stocked slot (like Simulation.order_aisles); lines of articles without stock are ignored."""
from __future__ import annotations

import importlib

_CACHE: dict = {}


def _grid(sim):
    from .ware_ops_grid import WareOpsGrid
    lay = sim.layout
    if _CACHE.get("layout") is not lay:
        _CACHE.clear()
        _CACHE.update(layout=lay, grid=WareOpsGrid(lay))
    return _CACHE["grid"]


def _orders(sim, orders, grid):
    from ware_ops_algos.algorithms import PickPosition, WarehouseOrder
    lay, out, ids = sim.layout, [], {}
    for o in orders:
        pos = []
        for sku, qty in o["lines"]:
            slots = sim.inv.sku_slots.get(sku)
            if not slots:
                continue
            s = min(slots, key=lambda x: (bool(lay.slot_reserve[x]), lay.D[lay.PACK, lay.slot_node[x]]))
            node = grid.pick_node(int(lay.slot_node[s]))
            if node is None:
                continue
            pos.append(PickPosition(order_number=o["id"], article_id=ids.setdefault(sku, len(ids)), amount=int(qty),
                                    pick_node=node, in_store=int(qty), article_name=sku))
        out.append(WarehouseOrder(order_id=o["id"], due_date=float(o["due"]), order_date=float(o.get("t", 0.0)),
                                  pick_positions=tuple(pos)))
    return out


def _build(algorithm, grid, batch_size, seed, similarity, routing, time_limit, rng_seed):
    algos = importlib.import_module("ware_ops_algos.algorithms")
    from ware_ops_algos.algorithms.batching import batching as B, seed_batching as S
    from ware_ops_algos.domain_models import Articles, DimensionType, PickCart
    from ware_ops_algos.domain_models.articles.models import ArticleType
    cart = PickCart(n_dimension=1, capacities=[int(batch_size)], dimensions=[DimensionType.ORDERS], n_boxes=1,
                    box_can_mix_orders=True)
    arts = Articles(tpe=ArticleType.STANDARD if hasattr(ArticleType, "STANDARD") else list(ArticleType)[0], articles=[])
    if algorithm == "fifo":
        return B.FifoBatching(cart, arts)
    if algorithm == "due_date":
        return B.DueDateBatching(cart, arts)
    if algorithm == "random":
        return B.RandomBatching(cart, arts, seed=rng_seed)
    if algorithm == "clark_wright":
        from .ware_ops_routing_names import ROUTING
        if routing not in ROUTING:
            raise ValueError(f"unknown routing '{routing}', have {sorted(ROUTING)}")
        kw = grid.algorithm_kwargs()
        kw["gen_item_sequence"] = False
        return B.ClarkAndWrightBatching(cart, arts, getattr(algos, ROUTING[routing]), kw, time_limit=time_limit)
    if algorithm == "seed":
        crit = {"most_positions": lambda: S.MostPositionsSeed(), "fewest_positions": lambda: S.FewestPositionsSeed(),
                "closest_to_depot": lambda: S.ClosestToDepotSeed(grid.distance_matrix, grid.start_node),
                "random": lambda: S.RandomSeed(rng_seed)}
        sim_m = {"shared_articles": lambda: S.SharedArticlesSimilarity(),
                 "min_distance": lambda: S.MinDistanceSimilarity(grid.distance_matrix)}
        if seed not in crit or similarity not in sim_m:
            raise ValueError(f"seed must be one of {sorted(crit)}, similarity one of {sorted(sim_m)}")
        return S.SeedBatching(cart, arts, crit[seed](), sim_m[similarity]())
    raise ValueError("algorithm must be fifo | due_date | random | seed | clark_wright")


def group(sim, orders, batch_size, algorithm: str = "seed", seed: str = "most_positions",
          similarity: str = "shared_articles", routing: str = "s_shape", time_limit: float = 20.0,
          rng_seed: int = 44):
    """Batching function for `batch_method: ware_ops` -> list of groups of order ids."""
    from ..integrations.ware_ops import require_library
    require_library()
    if len(orders) < 2 or int(batch_size) < 2:
        return [[o["id"]] for o in orders]
    grid = _grid(sim)
    algo = _build(algorithm, grid, batch_size, seed, similarity, routing, time_limit, rng_seed)
    wo = [o for o in _orders(sim, orders, grid) if o.pick_positions]
    empty = [[o["id"]] for o in orders if o["id"] not in {w.order_id for w in wo}]   # nothing pickable: alone
    if not wo:
        return empty
    sol = algo.solve(wo)
    return [[o.order_id for o in b.orders] for b in sol.batches] + empty
