"""Our walking graph in the (aisle, position) grid that the routing heuristics of `ware_ops_algos` expect.

Library model: nodes are `(x, y)`; x = aisle, y = position along the aisle; the first and last y (`min_aisle_position`,
`max_aisle_position`) are the front and back cross aisle. That is exactly our walkway grid:

    FX{a}      -> (a, 0)              front cross aisle of aisle a
    W{a}_{p}   -> (a, p)              position p (1-based) in aisle a
    BX{a}      -> (a, positions + 1)  back cross aisle
    everything else (IN, PACK, OUT, RET, GB, PROD, custom nodes) -> (0, k)   halls: aisle 0, never a pick node

Distances always come from OUR graph (metres along the walking graph incl. user edits), so the library only decides
the visiting order of the aisles and positions. Needs no library import itself."""
from __future__ import annotations

import re

import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import shortest_path

_W = re.compile(r"W(\d+)_(\d+)")
_FX = re.compile(r"FX(\d+)")
_BX = re.compile(r"BX(\d+)")


class WareOpsGrid:
    def __init__(self, layout, depot: str = "PACK"):
        g = layout.walk_graph
        self.layout = layout
        self.min_pos, self.max_pos = 0, int(layout.cfg.positions) + 1
        self.names = list(layout.names[:len(g.nodes)])               # walkway nodes come first in layout.names
        self.tuple_of: dict[str, tuple[int, int]] = {}
        hall = 0
        for name in self.names:
            m = _W.fullmatch(name)
            if m:
                self.tuple_of[name] = (int(m.group(1)), int(m.group(2)))
            elif _FX.fullmatch(name):
                self.tuple_of[name] = (int(_FX.fullmatch(name).group(1)), self.min_pos)
            elif _BX.fullmatch(name):
                self.tuple_of[name] = (int(_BX.fullmatch(name).group(1)), self.max_pos)
            else:
                hall += 1
                self.tuple_of[name] = (0, hall)
        self.name_of = {t: n for n, t in self.tuple_of.items()}
        self.nodes = [self.tuple_of[n] for n in self.names]
        self.node_to_idx = {t: i for i, t in enumerate(self.nodes)}
        self.idx_to_node = {i: t for t, i in self.node_to_idx.items()}
        idx = [layout.index[n] for n in self.names]
        D = layout.D[np.ix_(idx, idx)]
        self.distance_matrix = pd.DataFrame(D, index=pd.Index(self.nodes, tupleize_cols=False),
                                            columns=pd.Index(self.nodes, tupleize_cols=False))
        w = np.zeros((len(self.names), len(self.names)))
        pos = {n: i for i, n in enumerate(self.names)}
        for a, b, data in g.edges(data=True):
            w[pos[a], pos[b]] = w[pos[b], pos[a]] = float(data["w"])
        _, pred = shortest_path(csr_matrix(w), directed=False, return_predecessors=True)
        self.predecessor_matrix = pred                              # -9999 = no path (library convention)
        self.start_node = self.tuple_of[depot]
        fronts = [n for n in self.names if _FX.fullmatch(n)]
        if not fronts:
            raise ValueError("walking graph has no front cross aisle (FX nodes)")
        d0 = layout.index[depot]
        self.closest_node_to_start = self.tuple_of[min(fronts, key=lambda n: layout.D[d0, layout.index[n]])]

    def pick_node(self, shelf_node: int) -> tuple[int, int] | None:
        """Grid node in front of a shelf node (None if its access node is not a regular aisle position)."""
        name = self.layout.names[self.layout.walk_node_for(shelf_node)]
        t = self.tuple_of.get(name)
        return t if t is not None and _W.fullmatch(name) else None

    def algorithm_kwargs(self) -> dict:
        return dict(start_node=self.start_node, end_node=self.start_node,
                    closest_node_to_start=self.closest_node_to_start,
                    min_aisle_position=self.min_pos, max_aisle_position=self.max_pos,
                    distance_matrix=self.distance_matrix, predecessor_matrix=self.predecessor_matrix,
                    picker=[], node_list=self.nodes, node_to_idx=self.node_to_idx, idx_to_node=self.idx_to_node,
                    gen_item_sequence=True)
