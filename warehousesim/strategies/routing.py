from __future__ import annotations

from .base import PickRouting, register


@register("routing", "as_given")
class AsGiven(PickRouting):
    def order(self, sim, start, stops):
        return stops


@register("routing", "nearest_neighbor")
class NearestNeighbor(PickRouting):
    def order(self, sim, start, stops):
        lay, left, cur, out = sim.layout, list(stops), start, []
        while left:
            nxt = min(left, key=lambda s: lay.D[cur, lay.slot_node[s[0]]])
            left.remove(nxt)
            out.append(nxt)
            cur = lay.slot_node[nxt[0]]
        return out


@register("routing", "s_shape")
class SShape(PickRouting):
    """Aisle by aisle; direction alternates (classic S-shape heuristic)."""
    def order(self, sim, start, stops):
        lay = sim.layout
        def key(s):
            n = lay.slot_node[s[0]]
            a, p = int(lay.aisle_of[n]), int(lay.pos_of[n])
            return (a, p if a % 2 == 0 else -p)
        return sorted(stops, key=key)
