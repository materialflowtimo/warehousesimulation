"""Dashboard: initial filling of the shelves (file upload with checks, or a random start picture)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..data import initial_fill as fill


def render(st, sc, skus: pd.DataFrame, layout, path: Path, key: str = "init"):
    """Returns the scenario with the chosen initial stock settings applied."""
    modes = {"demand": "From the stock table (cover days of demand)", "file": "From a file (SKU and units per compartment)",
             "random": "Random start picture (fill level + ABC distribution)"}
    mode = st.radio("Initial stock of the shelves", list(modes), index=list(modes).index(sc.initial_stock),
                    format_func=modes.get, key=f"{key}_mode", horizontal=True)
    sc.initial_stock = mode

    if mode == "random":
        c = st.columns(3)
        sc.initial_fill = c[0].slider("Fill level: share of compartments occupied", 0.0, 1.0, float(sc.initial_fill),
                                      0.05, key=f"{key}_fill")
        c2 = st.columns(3)
        pct = {k: 100.0 * float(sc.initial_abc_share.get(k, 0.0)) for k in "ABC"}
        label = {"A": "ABC: % of the occupied compartments in class A", "B": "… in class B", "C": "… in class C"}
        val = {k: c2[i].number_input(label[k], 0.0, 100.0, round(pct[k], 2), 1.0, format="%g", key=f"{key}_{k}")
               for i, k in enumerate("ABC")}
        total = round(sum(val.values()), 6)
        if abs(total - 100.0) > 1e-6:
            st.error(f"A + B + C must add up to 100 % (now {total:g} %). The simulation keeps using the last valid "
                     f"distribution ({', '.join(f'{k} {pct[k]:g} %' for k in 'ABC')}) until this is fixed.")
        else:
            sc.initial_abc_share = {k: v / 100.0 for k, v in val.items()}
        sc.initial_slot_fill_min = c[1].slider("Each compartment is filled to at least", 0.05, 1.0,
                                               float(sc.initial_slot_fill_min), 0.05, key=f"{key}_min")
        st.caption("The compartments of each class are given to articles of that class, drawn by their demand (fast "
                   "movers get more compartments); each compartment holds one article, filled to a random level. "
                   "Fixed articles start in their fixed place. Same seed = same picture.")
    elif mode == "file":
        st.caption("One row per compartment: `location` (compartment name such as A5_3-2, or a shelf node with a single "
                   "compartment), `sku`, `qty` (units). Every row is checked: known location and article, one article per "
                   "compartment, the units must fit the compartment by volume, one unit must fit its size, hazmat rule. "
                   "Rows that fail are skipped.")
        tmpl = fill.location_table(layout)
        t = tmpl[["location", "node", "volume_l", "size_cm", "hazmat"]].assign(sku="", qty="")
        st.download_button("Template with all compartments (CSV)", t[["location", "sku", "qty", "node", "volume_l",
                                                                      "size_cm", "hazmat"]].to_csv(index=False),
                           "initial_stock_template.csv", key=f"{key}_tmpl")
        up = st.file_uploader("Initial stock file (CSV)", type=["csv", "txt"], key=f"{key}_up")
        df = None
        if up is not None:
            try:
                df = fill.read_file(up)
            except Exception as e:
                st.error(f"File cannot be read: {e}")
        elif path.exists():
            df = fill.read_file(path)
            st.caption(f"Using the saved file {path.name} ({len(df)} rows). Upload a new file to replace it.")
        if df is not None:
            ok, issues = fill.check_rows(df, layout, skus, sc.walker_only)
            st.success(f"{len(ok)} of {len(df)} rows are valid: {int(ok.qty.sum()) if len(ok) else 0} units of "
                       f"{ok.sku.nunique() if len(ok) else 0} articles in {len(ok)} compartments "
                       f"({100 * len(ok) / max(1, len(tmpl)):.0f} % of the {len(tmpl)} compartments).")
            if len(issues):
                st.warning(f"{len(issues)} rows have problems and are skipped:")
                st.dataframe(issues, width="stretch", hide_index=True)
            if up is not None and st.button("Use this file", key=f"{key}_save", type="primary"):
                df.to_csv(path, index=False)
                st.session_state[f"{key}_msg"] = f"Saved as {path.name}; the simulation re-runs with it."
                st.rerun()
        if path.exists():
            sc.initial_stock_file = str(path)
            if st.button("Remove the saved file", key=f"{key}_rm"):
                path.unlink()
                st.rerun()
        else:
            st.info("No file saved yet: the shelves start empty until you upload and use one.")
    msg = st.session_state.pop(f"{key}_msg", None)
    if msg:
        st.success(msg)
    return sc


def report(st, ev: pd.DataFrame, layout) -> None:
    """Initial filling as it was simulated (from the stock_init events at t = 0)."""
    shelf = layout.slot_area == "shelf"
    init = ev[(ev.event == "stock_init") & ev.slot.notna()]
    init = init[shelf[init.slot.astype(int).to_numpy()]]
    n = int(shelf.sum())
    c = st.columns(4)
    c[0].metric("Compartments occupied at start", f"{init.slot.nunique()} / {n}",
                f"{100 * init.slot.nunique() / max(1, n):.0f} %")
    c[1].metric("Shelf volume filled at start", f"{100 * init.volume.sum() / max(1e-9, layout.slot_vol[shelf].sum()):.0f} %")
    c[2].metric("Articles stocked at start", int(init.sku.nunique()))
    c[3].metric("Units at start", int(init.qty.sum()))
