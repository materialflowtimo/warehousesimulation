"""Per-article settings that are edited by hand (dashboard: Parameters -> "Articles") and kept in one small CSV:

    sku, putaway_mode (fixed|chaotic), fixed_location (bay node 'A5_3' or compartment 'A5_3-2'), handling (direct|unpack|repack)

Only rows that differ from the generated / imported article table are stored; an empty cell = keep the value of the
article table. The file is applied to the workload in `Warehouse.__init__` (scenario key `article_table`)."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pandas as pd

COLUMNS = ["sku", "putaway_mode", "fixed_location", "handling"]
MODES = ("fixed", "chaotic")
HANDLING = ("direct", "unpack", "repack")


def load_table(path) -> pd.DataFrame | None:
    if not path or not Path(path).exists():
        return None
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    if "sku" not in df:
        raise ValueError(f"{path}: column 'sku' is missing")
    for c in COLUMNS[1:]:
        if c not in df:
            df[c] = ""
    for col, ok in (("putaway_mode", MODES), ("handling", HANDLING)):
        bad = ~df[col].isin(("", *ok))
        if bad.any():
            raise ValueError(f"{path}: invalid {col} '{df[col][bad].iloc[0]}' (allowed: {', '.join(ok)})")
    return df[COLUMNS]


def merge_skus(sk: pd.DataFrame, path) -> pd.DataFrame:
    """Article table `sk` with the hand-edited settings of the CSV applied (a copy)."""
    sk = sk.copy()
    for c, default in (("putaway_mode", "chaotic"), ("fixed_location", ""), ("handling", "direct")):
        if c not in sk:
            sk[c] = default
        sk[c] = sk[c].astype(object)
    df = load_table(path)
    if df is None or df.empty:
        return sk
    pos = {s: i for i, s in enumerate(sk.sku)}
    for row in df.itertuples(index=False):
        i = pos.get(row.sku)
        if i is None:
            continue
        for c in COLUMNS[1:]:
            v = getattr(row, c)
            if v != "":
                sk.iloc[i, sk.columns.get_loc(c)] = v
        if row.fixed_location != "" and row.putaway_mode == "":
            sk.iloc[i, sk.columns.get_loc("putaway_mode")] = "fixed"
    return sk


def apply_table(wl, path):
    """Workload with the article table applied (returns `wl` itself if there is nothing to apply)."""
    df = load_table(path)
    if df is None or df.empty:
        return wl
    return replace(wl, skus=merge_skus(wl.skus, path))


def diff_rows(base: pd.DataFrame, edited: pd.DataFrame) -> pd.DataFrame:
    """Rows of `edited` (sku + COLUMNS[1:]) that differ from `base`; unchanged cells are left empty."""
    b = base.set_index("sku")[COLUMNS[1:]].astype(str)
    e = edited.set_index("sku")[COLUMNS[1:]].astype(str).reindex(b.index)
    rows = []
    for sku in b.index:
        if sku not in e.index or e.loc[sku].isna().all():
            continue
        r = {c: (e.loc[sku, c] if e.loc[sku, c] != b.loc[sku, c] else "") for c in COLUMNS[1:]}
        if any(r.values()):
            rows.append({"sku": sku, **r})
    return pd.DataFrame(rows, columns=COLUMNS)


def valid_locations(layout) -> list[str]:
    """Names that `fixed_location` may take: shelf bay nodes and their compartments."""
    nodes = [n for n in layout.names if layout.meta[n]["zone"] == "storage" and layout.meta[n].get("area") == "shelf"]
    comps = sorted(set(getattr(layout, "slot_sublocation_names", {}).values()))
    return sorted(set(nodes) | set(comps))
