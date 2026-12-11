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
        self.pending_sku: dict[int, str] = {}
        self.slot_sku: dict[int, str] = {}
        self.fixed_for: dict[int, str] = {}                              # slot -> the one SKU that owns it (fixed place)

    def claim_space(self, slot: int, volume: float, sku: str | None = None) -> None:
        if sku is not None:
            if not self.slot_accepts(slot, sku):
                raise ValueError(f"slot {slot} already contains or is reserved for a different SKU")
            self.pending_sku[slot] = sku
        self.free[slot] -= volume
        assert self.free[slot] >= -1e-6, "slot overfilled"

    def compatible_mask(self, sku: str) -> np.ndarray:
        """Boolean mask of slots that may take `sku` (empty, or already holding / reserved for this SKU)."""
        m = np.ones(len(self.free), dtype=bool)
        for slot, other in self.slot_sku.items():
            if other != sku:
                m[slot] = False
        for slot, other in self.pending_sku.items():
            m[slot] = other == sku
        for slot, owner in self.fixed_for.items():                       # a fixed place is closed to other SKUs
            if owner != sku:
                m[slot] = False
        return m

    def sublocation_name(self, slot: int) -> str | None:
        if hasattr(self.layout, "slot_sublocation_names"):
            return self.layout.slot_sublocation_names.get(slot)
        return None

    def slot_accepts(self, slot: int, sku: str) -> bool:
        """A slot may contain or be reserved for only one SKU."""
        owner = self.fixed_for.get(slot)
        if owner is not None and owner != sku:
            return False
        reserved_sku = self.pending_sku.get(slot)
        if reserved_sku is not None:
            return reserved_sku == sku
        occupied_sku = self.slot_sku.get(slot)
        if occupied_sku is not None and occupied_sku != sku:
            return False
        return True

    def add(self, slot: int, sku: str, qty: int) -> None:
        if not self.slot_accepts(slot, sku):
            raise ValueError(f"slot {slot} already contains a different SKU")
        d = self.sku_slots[sku]
        d[slot] = d.get(slot, 0) + qty
        self.slot_sku[slot] = sku
        if self.pending_sku.get(slot) == sku:
            del self.pending_sku[slot]

    def remove(self, slot: int, sku: str, qty: int) -> None:
        d = self.sku_slots[sku]
        d[slot] -= qty
        assert d[slot] >= 0, "negative stock"
        self.reserved[(slot, sku)] -= qty
        if d[slot] == 0:
            del d[slot]
            self.slot_sku.pop(slot, None)
        self.free[slot] = min(self.layout.slot_vol[slot], self.free[slot] + qty * self.uv[sku])

    def allocate(self, sku: str, qty: int, ref_node: int, allow_pallet: bool = True) -> list[tuple[int, int]]:
        """Reserve up to qty from slots nearest to ref_node. Returns [(slot, qty)]. `allow_pallet` False: the pallet
        rack is not picked from (only replenished from)."""
        lay = self.layout
        cands = sorted(((s, q) for s, q in self.sku_slots.get(sku, {}).items()   # forward slots first, then nearest
                        if allow_pallet or lay.slot_area[s] != "pallet"),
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
