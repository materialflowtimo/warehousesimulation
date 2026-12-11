"""Dashboard editor: storage policy (fixed place / chaotic) and handling type per article.

Edits are saved to one small CSV (assets/article_table.csv, see data/articles.py) that holds only the differences to the
generated / imported article table; the simulation applies it when it starts."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from ..data.articles import COLUMNS, HANDLING, MODES, diff_rows, merge_skus, valid_locations


def render(st, base_skus: pd.DataFrame, layout, path: Path, key: str = "articles") -> None:
    cur = merge_skus(base_skus, path if path.exists() else None)
    cols = ["sku", "abc", "weight_kg", "unit_volume", "putaway_mode", "fixed_location", "handling"]
    cur = cur[[c for c in cols if c in cur]].reset_index(drop=True)
    locations = valid_locations(layout)

    n_fixed = int((cur.putaway_mode == "fixed").sum())
    st.caption(f"{len(cur)} articles · {n_fixed} fixed · {len(cur) - n_fixed} chaotic · "
               f"handling: " + ", ".join(f"{int((cur.handling == h).sum())} {h}" for h in HANDLING)
               + f" · edits are stored in {path.name}")
    st.caption("fixed = the article always goes to its ONE storage place (fixed_location: a shelf node such as A5_3 or "
               "one of its compartments such as A5_3-2; empty = the closest free suitable place to packing is used). "
               "chaotic = the 'Putaway' strategy chooses. handling: direct = take it (label is on) · unpack = take out "
               "of the carton (label is on) · repack = take out of the carton, repack and relabel.")

    f = st.columns([2, 1, 1, 1])
    text = f[0].text_input("Filter (article id contains)", "", key=f"{key}_q")
    abc = f[1].multiselect("ABC", sorted(cur.abc.unique()) if "abc" in cur else [], key=f"{key}_abc")
    mode = f[2].selectbox("Storage", ["all", *MODES], key=f"{key}_mode")
    hand = f[3].selectbox("Handling", ["all", *HANDLING], key=f"{key}_hand")
    mask = pd.Series(True, index=cur.index)
    if text:
        mask &= cur.sku.str.contains(text, case=False, regex=False)
    if abc:
        mask &= cur.abc.isin(abc)
    if mode != "all":
        mask &= cur.putaway_mode == mode
    if hand != "all":
        mask &= cur.handling == hand
    shown = cur[mask]

    edited = st.data_editor(
        shown, key=f"{key}_editor", hide_index=True, width="stretch", height=360,
        disabled=[c for c in ("sku", "abc", "weight_kg", "unit_volume") if c in shown],
        column_config={
            "putaway_mode": st.column_config.SelectboxColumn("storage", options=list(MODES), required=True),
            "fixed_location": st.column_config.SelectboxColumn("fixed_location", options=["", *locations]),
            "handling": st.column_config.SelectboxColumn("handling", options=list(HANDLING), required=True),
        })

    def save(full: pd.DataFrame, msg: str):
        full = full.copy()
        full.loc[full.putaway_mode != "fixed", "fixed_location"] = ""      # only fixed articles have a place
        rows = diff_rows(merge_skus(base_skus, None), full)
        if rows.empty:
            path.unlink(missing_ok=True)
        else:
            rows[COLUMNS].to_csv(path, index=False)
        st.session_state[f"{key}_msg"] = msg
        st.rerun()

    full = cur.copy()
    full.loc[edited.index, ["putaway_mode", "fixed_location", "handling"]] = edited[
        ["putaway_mode", "fixed_location", "handling"]]
    dup = full[(full.putaway_mode == "fixed") & (full.fixed_location != "")]
    dup = dup[dup.duplicated("fixed_location", keep=False)]
    if len(dup):
        st.warning(f"{dup.fixed_location.nunique()} places are given to more than one fixed article "
                   f"({', '.join(dup.fixed_location.unique()[:5])} …): only the first one gets it, the others are "
                   "treated as chaotic.")
    c = st.columns(4)
    if c[0].button("Save changes", key=f"{key}_save", type="primary"):
        save(full, "Saved. The simulation re-runs with the new article settings.")
    bm = c[1].selectbox("Set all shown to storage", ["–", *MODES], key=f"{key}_bm")
    bh = c[2].selectbox("… and handling", ["–", *HANDLING], key=f"{key}_bh")
    if c[3].button(f"Apply to the {len(shown)} shown", key=f"{key}_bulk") and (bm != "–" or bh != "–"):
        bulk = cur.copy()
        if bm != "–":
            bulk.loc[shown.index, "putaway_mode"] = bm
        if bh != "–":
            bulk.loc[shown.index, "handling"] = bh
        save(bulk, f"Set {len(shown)} articles.")
    if path.exists() and st.button("Discard all edits (back to the generated / imported values)", key=f"{key}_reset"):
        path.unlink()
        st.session_state[f"{key}_msg"] = "All article edits discarded."
        st.rerun()
    msg = st.session_state.pop(f"{key}_msg", None)
    if msg:
        st.success(msg)
