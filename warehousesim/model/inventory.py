"""Stock state: per slot free volume, per slot/sku quantity, with reservations."""
from __future__ import annotations

from collections import defaultdict

import numpy as np

from .layout import Layout


class Inventory:
    def __init__(self, layout: Layout, unit_volume: dict[str, float]):
        self.layout = layout
        self.uv = unit_volume
        self.free = layout.slot_vol.copy()
        self.sku_slots: dict[str, dict[int, int]] = defaultdict(dict)   # sku -> slot -> qty
        self.reserved: dict[tuple[int, str], int] = defaultdict(int)    # (slot, sku) -> qty
        self.overflow: dict[str, int] = defaultdict(int)

    def claim_space(self, slot: int, volume: float) -> None:
        self.free[slot] -= volume
        assert self.free[slot] >= -1e-6, "slot overfilled"

    def add(self, slot: int, sku: str, qty: int) -> None:
        d = self.sku_slots[sku]
        d[slot] = d.get(slot, 0) + qty

    def remove(self, slot: int, sku: str, qty: int) -> None:
        d = self.sku_slots[sku]
        d[slot] -= qty
        assert d[slot] >= 0, "negative stock"
        self.reserved[(slot, sku)] -= qty
        if d[slot] == 0:
            del d[slot]
        self.free[slot] = min(self.layout.slot_vol[slot], self.free[slot] + qty * self.uv[sku])

    def allocate(self, sku: str, qty: int, ref_node: int) -> list[tuple[int, int]]:
        """Reserve up to qty from slots nearest to ref_node. Returns [(slot, qty)]."""
        lay = self.layout
        cands = sorted(self.sku_slots.get(sku, {}).items(),   # forward slots first, then nearest
                       key=lambda kv: (bool(lay.slot_reserve[kv[0]]), lay.D[ref_node, lay.slot_node[kv[0]]]))
        out, need = [], qty
        for slot, have in cands:
            avail = have - self.reserved[(slot, sku)]
            if avail <= 0:
                continue
            take = min(avail, need)
            self.reserved[(slot, sku)] += take
            out.append((slot, take))
            need -= take
            if need == 0:
                break
        return out

    def available(self, sku: str, reserve: bool) -> int:
        lay = self.layout
        return sum(q - self.reserved[(s, sku)] for s, q in self.sku_slots.get(sku, {}).items()
                   if bool(lay.slot_reserve[s]) == reserve)

    def total_stock(self, sku: str) -> int:
        return sum(self.sku_slots.get(sku, {}).values())

    def fill_ratio(self) -> float:
        return float(1 - self.free.sum() / self.layout.slot_vol.sum())
