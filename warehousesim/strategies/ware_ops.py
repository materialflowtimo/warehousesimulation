"""Pick routing with the heuristics of `ware_ops_algos` (needs Python 3.13 + the library, see
docs/external_algorithms.md).

    routing: {name: ware_ops, algorithm: s_shape}      # s_shape | return | midpoint | largest_gap | nearest_neighbour |
                                                       # u_shape | pick_list

The library decides the order in which aisles/positions are visited (a tour starts and ends at the packing area);
walking distances are our own (see integrations/ware_ops_grid.py). Tours it cannot handle (e.g. a pick position
whose access node is not a regular aisle position) fall back to the nearest-neighbour order of `routing: nearest_neighbor`;
`fallbacks` counts them."""
from __future__ import annotations

from .base import PickRouting, register
from .routing import NearestNeighbor

from ..integrations.ware_ops_routing_names import ROUTING as ALGORITHMS


@register("routing", "ware_ops")
class WareOpsRouting(PickRouting):
    def __init__(self, algorithm: str = "s_shape"):
        if algorithm not in ALGORITHMS:
            raise ValueError(f"unknown ware_ops routing '{algorithm}', have {sorted(ALGORITHMS)}")
        import importlib

        from ..integrations.ware_ops import require_library
        require_library()
        self.cls = getattr(importlib.import_module("ware_ops_algos.algorithms"), ALGORITHMS[algorithm])
        self.algorithm = algorithm
        self._grid = self._alg = self._layout = None
        self.fallbacks = 0
        self._fallback = NearestNeighbor()

    def _prepare(self, layout):
        from ..integrations.ware_ops_grid import WareOpsGrid
        if self._layout is not layout:
            self._grid = WareOpsGrid(layout)
            self._alg = self.cls(**self._grid.algorithm_kwargs())
            self._layout = layout

    def order(self, sim, start, stops):
        if len(stops) < 2:
            return list(stops)
        lay = sim.layout
        self._prepare(lay)
        grid, ids = self._grid, {}
        try:
            from ware_ops_algos.algorithms import PickPosition
            positions, by_node = [], {}
            for s in stops:
                node = grid.pick_node(int(lay.slot_node[s[0]]))
                if node is None:
                    raise ValueError("pick node is not a regular aisle position")
                by_node.setdefault(node, []).append(s)
                positions.append(PickPosition(order_number=0, article_id=ids.setdefault(s[1], len(ids)),
                                              amount=int(s[2]), pick_node=node, in_store=int(s[2]),
                                              article_name=s[1]))
            self._alg.reset_parameters()
            seq = self._alg.solve(positions).route.item_sequence
            out = []
            for node in seq:                                     # first visit of a node = pick all its stops there
                out += by_node.pop(node, [])
            if by_node:
                raise ValueError("routing did not visit every pick node")
            return out
        except Exception:
            self.fallbacks += 1
            return self._fallback.order(sim, start, stops)
