"""Truck plan: which truck arrives when with which pallets. Three sources (scenario.inbound.source):
deliveries  the generated / imported deliveries are grouped into `trucks_per_day` trucks per day (dummy data);
list        inbound.truck_list (table in the dashboard / YAML);
file        CSV with the columns truck_id, day, hour, sku, pallets, units_per_pallet (units_per_pallet 0 = full pallet)."""
from __future__ import annotations

import pandas as pd

DAY = 86400.0
FILE_COLUMNS = ["truck_id", "day", "hour", "sku", "pallets", "units_per_pallet"]


def trucks_from_rows(rows: pd.DataFrame, uv: dict, full_volume: float) -> list[dict]:
    miss = [c for c in FILE_COLUMNS if c not in rows.columns]
    if miss:
        raise ValueError(f"truck list: missing columns {miss} (needed: {FILE_COLUMNS})")
    out: dict[str, dict] = {}
    unknown = sorted(set(rows.sku.astype(str)) - set(uv))
    if unknown:
        raise ValueError(f"truck list: unknown articles {unknown[:5]}{' ...' if len(unknown) > 5 else ''}")
    for r in rows.itertuples():
        tr = out.setdefault(str(r.truck_id), dict(id=str(r.truck_id), ts=float(r.day) * DAY + float(r.hour) * 3600, pallets=[]))
        per = int(r.units_per_pallet) or max(1, int(full_volume // uv[str(r.sku)]))
        tr["pallets"] += [(str(r.sku), per)] * max(1, int(r.pallets))
    return sorted(out.values(), key=lambda t: t["ts"])


def build_trucks(sc, wl, uv: dict) -> list[dict]:
    ib = sc.inbound
    full = float(sc.workload.max_hu_volume)
    if ib.source == "list":
        rows = pd.DataFrame([dict(truck_id=t.id, day=t.day, hour=t.hour, sku=l.sku, pallets=l.pallets,
                                  units_per_pallet=l.units_per_pallet) for t in ib.truck_list for l in t.lines],
                            columns=FILE_COLUMNS)
        return trucks_from_rows(rows, uv, full)
    if ib.source == "file":
        return trucks_from_rows(pd.read_csv(ib.truck_file), uv, full)
    d = wl.deliveries                              # one delivery row = one handling unit = one pallet
    hours = list(ib.hours) or [8.0]
    n = max(1, int(ib.trucks_per_day))
    out: dict[tuple, dict] = {}
    day_of = (d.ts // DAY).astype(int)
    counter: dict[int, int] = {}
    for did, ts, sku, qty, day in zip(d.delivery_id, d.ts, d.sku, d.qty, day_of):
        k = counter.get(day, 0)
        counter[day] = k + 1
        j = k % n
        tr = out.setdefault((day, j), dict(id=f"T{day:03d}-{j + 1}", ts=day * DAY + float(hours[j % len(hours)]) * 3600, pallets=[]))
        tr["pallets"].append((str(sku), int(qty)))
    return sorted(out.values(), key=lambda t: t["ts"])
