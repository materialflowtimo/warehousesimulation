"""Initial filling of the shelves (the stock at t = 0).

Three modes (scenario key `initial_stock`):
  demand   stock from the generated / imported stock table (default: `initial_cover_days` of demand per article)
  file     one row per compartment: which SKU lies there and how many units  (CSV: location, sku, qty)
  random   random start picture from a fill level and an ABC distribution (no file needed)

File rows are checked before use (`check_rows`): known location and SKU, one SKU per compartment, the units must fit
the compartment by volume, a single unit must fit its dimensions, hazmat rule, shelf articles only. Rows that fail are
skipped by the simulation and reported (`issues`)."""
from __future__ import annotations

import numpy as np
import pandas as pd

COLUMNS = ["location", "sku", "qty"]


def location_table(layout) -> pd.DataFrame:
    """All shelf compartments: name (use it as `location`), bay node, volume [l], size [cm]. Template for the file."""
    rows = []
    for slot in range(layout.n_slots):
        if layout.slot_area[slot] != "shelf":
            continue
        name = layout.slot_sublocation_names.get(slot) or layout.names[int(layout.slot_node[slot])]
        d = layout.slot_dims[slot]
        rows.append(dict(location=name, node=layout.names[int(layout.slot_node[slot])], slot=slot,
                         volume_l=round(float(layout.slot_vol[slot]), 1),
                         size_cm=f"{d[0]:.0f}x{d[1]:.0f}x{d[2]:.0f}", hazmat=bool(layout.slot_hazmat[slot])))
    return pd.DataFrame(rows)


def read_file(path_or_buffer) -> pd.DataFrame:
    df = pd.read_csv(path_or_buffer, dtype=str, keep_default_na=False)
    df.columns = [c.strip().lower() for c in df.columns]
    df = df.rename(columns={"sublocation": "location", "compartment": "location", "article": "sku", "units": "qty",
                            "quantity": "qty"})
    missing = [c for c in COLUMNS if c not in df]
    if missing:
        raise ValueError(f"initial stock file: column(s) {missing} missing (needed: {', '.join(COLUMNS)})")
    df = df[COLUMNS].copy()
    for c in COLUMNS:
        df[c] = df[c].str.strip()
    return df[(df.sku != "") | (df.qty != "")].reset_index(drop=True)        # empty compartments may stay listed


def _unit_dims(skus: pd.DataFrame) -> dict:
    if {"length_cm", "width_cm", "height_cm"} <= set(skus.columns):
        dd = np.sort(skus[["length_cm", "width_cm", "height_cm"]].to_numpy(float), axis=1)[:, ::-1]
    else:
        dd = np.repeat(np.cbrt(skus.unit_volume.to_numpy(float) * 1000)[:, None], 3, axis=1)
    return dict(zip(skus.sku, map(tuple, dd)))


def check_rows(df: pd.DataFrame, layout, skus: pd.DataFrame, walker_only: bool = True):
    """-> (ok rows as DataFrame[location, sku, qty(int), slot], issues as DataFrame[row, location, sku, problem])."""
    by_name = {nm: s for s, nm in layout.slot_sublocation_names.items() if layout.slot_area[s] == "shelf"}
    by_node: dict[str, list[int]] = {}
    for s in range(layout.n_slots):
        if layout.slot_area[s] == "shelf":
            by_node.setdefault(layout.names[int(layout.slot_node[s])], []).append(s)
    uv = dict(zip(skus.sku, skus.unit_volume.astype(float)))
    hz = dict(zip(skus.sku, skus["hazmat"] if "hazmat" in skus else [False] * len(skus)))
    over = dict(zip(skus.sku, skus["oversize"] if "oversize" in skus else [False] * len(skus)))
    rack = dict(zip(skus.sku, skus["racking"] if "racking" in skus else [False] * len(skus)))
    dims = _unit_dims(skus)
    issues, ok, used = [], [], {}

    def bad(i, r, why):
        issues.append(dict(row=i + 2, location=r.location, sku=r.sku, problem=why))

    for i, r in enumerate(df.itertuples(index=False)):
        if r.sku == "" and r.qty in ("", "0"):
            continue
        if r.location in by_name:
            slot = by_name[r.location]
        elif len(by_node.get(r.location, [])) == 1:
            slot = by_node[r.location][0]
        elif r.location in by_node:
            bad(i, r, f"'{r.location}' has {len(by_node[r.location])} compartments: name the compartment, "
                      f"e.g. '{layout.slot_sublocation_names.get(by_node[r.location][0], r.location)}'")
            continue
        else:
            bad(i, r, "unknown location")
            continue
        if r.sku not in uv:
            bad(i, r, "unknown SKU")
            continue
        try:
            qty = int(float(r.qty))
        except ValueError:
            bad(i, r, "qty is not a number")
            continue
        if qty <= 0 or float(r.qty) != qty:
            bad(i, r, "qty must be a positive whole number")
            continue
        if not walker_only and (over[r.sku] or rack[r.sku]):
            bad(i, r, "oversize/racking article cannot lie on a shelf")
            continue
        if slot in used and used[slot] != r.sku:
            bad(i, r, f"compartment already holds {used[slot]} (one SKU per compartment)")
            continue
        vol = qty * uv[r.sku]
        cap = float(layout.slot_vol[slot])
        if vol > cap + 1e-9:
            bad(i, r, f"does not fit by volume: {qty} units = {vol:.1f} l, compartment {cap:.1f} l "
                      f"(max {int(cap // uv[r.sku])} units)")
            continue
        if not all(dims[r.sku][k] <= layout.slot_dims[slot][k] + 1e-9 for k in range(3)):
            bad(i, r, "one unit does not fit the compartment size")
            continue
        if bool(hz[r.sku]) != bool(layout.slot_hazmat[slot]):
            bad(i, r, "hazmat rule: hazmat articles only in hazmat aisles, others not there")
            continue
        if used.get(slot) == r.sku:                       # same SKU listed twice for one compartment: add up
            prev = next(x for x in ok if x["slot"] == slot)
            if (prev["qty"] + qty) * uv[r.sku] > cap + 1e-9:
                bad(i, r, "second row for the same compartment: together they do not fit by volume")
                continue
            prev["qty"] += qty
            continue
        used[slot] = r.sku
        ok.append(dict(location=r.location, sku=r.sku, qty=qty, slot=slot))
    return (pd.DataFrame(ok, columns=[*COLUMNS, "slot"]),
            pd.DataFrame(issues, columns=["row", "location", "sku", "problem"]))


def abc_shares(a: float, b: float, c: float) -> dict[str, float]:
    t = max(1e-9, a + b + c)
    return {"A": a / t, "B": b / t, "C": c / t}
