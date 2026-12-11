"""Editor for shelf compartments (Faecher): compartment types, shelf-node types and the node -> type assignment.

Data (all stored in assets/shelf_locations.json next to the node coordinates):
  sublocation_categories          {id: {name, width_cm, length_cm, height_cm}}       compartment types (small, ...)
  location_categories             {id: {name, sublocations: [{category, overrides}]}} shelf-node types (A, B, ...)
  location_category_assignments   {node name: node type id}                           missing -> "standard" (1 compartment)
"""
from __future__ import annotations

import re

import pandas as pd

SEED_COMPARTMENT_TYPES = {
    "small": {"name": "Small", "width_cm": 60.0, "length_cm": 40.0, "height_cm": 40.0},
    "medium": {"name": "Medium", "width_cm": 100.0, "length_cm": 60.0, "height_cm": 66.0},
    "large": {"name": "Large", "width_cm": 120.0, "length_cm": 80.0, "height_cm": 100.0},
}
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def ensure_defaults(mapping: dict) -> None:
    """Make sure the compartment/node-type keys exist; the default node type has ONE compartment."""
    cats = mapping.setdefault("sublocation_categories", {})
    if not cats:
        cats.update({k: dict(v) for k, v in SEED_COMPARTMENT_TYPES.items()})
    types = mapping.setdefault("location_categories", {})
    if "standard" not in types:
        first = "medium" if "medium" in cats else next(iter(cats))
        types["standard"] = {"name": "Standard", "sublocations": [{"category": first, "overrides": {}}]}
    mapping.setdefault("location_category_assignments", {})


def category_of(item) -> str:
    return item if isinstance(item, str) else item.get("category", "standard")


def type_counts(node_type: dict) -> dict[str, int]:
    """{compartment type id: how many} of a node type."""
    out: dict[str, int] = {}
    for item in node_type.get("sublocations", []):
        c = category_of(item)
        out[c] = out.get(c, 0) + 1
    return out


def sublocations_from_counts(counts: dict[str, int]) -> list[dict]:
    """Expand {small: 2, medium: 1} -> an ordered compartment list (order = order of the counts)."""
    return [{"category": c, "overrides": {}} for c, n in counts.items() for _ in range(int(n))]


def assign_type(mapping: dict, nodes: list[str], type_id: str) -> None:
    a = mapping.setdefault("location_category_assignments", {})
    for n in nodes:
        if type_id == "standard":
            a.pop(n, None)               # standard is the default -> keep the file small
        else:
            a[n] = type_id


def node_type_usage(mapping: dict, shelf_nodes: list[str]) -> dict[str, int]:
    """How many shelf nodes use each node type (unassigned nodes count as 'standard')."""
    a = mapping.get("location_category_assignments", {})
    use: dict[str, int] = {}
    for n in shelf_nodes:
        t = a.get(n, "standard")
        use[t] = use.get(t, 0) + 1
    return use


def render(st, mapping: dict, layout, save, n_skus: int | None = None) -> None:
    """Streamlit UI. `save(mapping)` persists the mapping (draft + simulation file); the page reruns afterwards."""
    ensure_defaults(mapping)
    cats = mapping["sublocation_categories"]
    types = mapping["location_categories"]
    shelf_nodes = [n for n in layout.names
                   if layout.meta[n]["zone"] == "storage" and layout.meta[n].get("area") == "shelf"]
    usage = node_type_usage(mapping, shelf_nodes)

    st.subheader("Compartments (Fächer) and shelf node types")
    st.caption("Each compartment holds exactly one SKU. A node type says how many compartments of which "
               "compartment type a shelf node has. Nodes without an assignment use the type 'standard' "
               "(one compartment). Racking nodes are not affected.")
    if not getattr(layout.cfg, "compartment_slots", False):
        st.warning("This scenario does not use compartments as storage slots yet (layout.compartment_slots is false) – "
                   "the settings are saved but only affect the detailed view. The 'plan' scenario enables it.")

    # ---- 1. compartment types
    st.markdown("**1. Compartment types** (size of one compartment)")
    cat_df = pd.DataFrame([{"ID": k, "Name": v.get("name", k), "Width cm": float(v.get("width_cm", 100)),
                            "Length cm": float(v.get("length_cm", 60)), "Height cm": float(v.get("height_cm", 66))}
                           for k, v in cats.items()])
    cat_edit = st.data_editor(
        cat_df, key="compartment_type_editor", hide_index=True, width="stretch", num_rows="dynamic",
        column_config={"ID": st.column_config.TextColumn(required=True, help="letters, digits, _ and -"),
                       "Name": st.column_config.TextColumn(required=True),
                       "Width cm": st.column_config.NumberColumn(min_value=1.0, step=1.0, required=True),
                       "Length cm": st.column_config.NumberColumn(min_value=1.0, step=1.0, required=True),
                       "Height cm": st.column_config.NumberColumn(min_value=1.0, step=1.0, required=True)})
    if st.button("Save compartment types", key="save_compartment_types"):
        new, errors = {}, []
        for _, r in cat_edit.iterrows():
            cid = str(r["ID"]).strip()
            if not cid or cid == "nan":
                continue
            if not ID_PATTERN.fullmatch(cid):
                errors.append(f"Invalid ID '{cid}'.")
            elif cid in new:
                errors.append(f"Duplicate ID '{cid}'.")
            else:
                new[cid] = {"name": str(r["Name"]).strip() or cid, "width_cm": float(r["Width cm"]),
                            "length_cm": float(r["Length cm"]), "height_cm": float(r["Height cm"])}
        if not new:
            errors.append("At least one compartment type is required.")
        for tid, t in types.items():
            gone = [c for c in type_counts(t) if c not in new]
            if gone:
                errors.append(f"Compartment type(s) {', '.join(gone)} are used by node type '{tid}' – "
                              "remove them from the node type first.")
        if errors:
            st.error("\n".join(f"- {e}" for e in errors))
        else:
            mapping["sublocation_categories"] = new
            save(mapping)
            st.rerun()

    # ---- 2. node types
    st.markdown("**2. Shelf node types** (how many compartments of each type)")
    cat_ids = list(cats)
    rows = []
    for tid, t in types.items():
        counts = type_counts(t)
        rows.append({"ID": tid, "Name": t.get("name", tid), **{f"n:{c}": counts.get(c, 0) for c in cat_ids},
                     "Nodes": usage.get(tid, 0)})
    cfg = {"ID": st.column_config.TextColumn(required=True, help="'standard' is the default and cannot be removed"),
           "Name": st.column_config.TextColumn(required=True),
           "Nodes": st.column_config.NumberColumn("Nodes using it", disabled=True)}
    for c in cat_ids:
        cfg[f"n:{c}"] = st.column_config.NumberColumn(f"# {cats[c].get('name', c)}", min_value=0, step=1,
                                                      default=0, format="%d")
    type_edit = st.data_editor(pd.DataFrame(rows), key="node_type_editor", hide_index=True, width="stretch",
                               num_rows="dynamic", column_config=cfg)
    if st.button("Save node types", key="save_node_types"):
        new, errors = {}, []
        for _, r in type_edit.iterrows():
            tid = str(r["ID"]).strip()
            if not tid or tid == "nan":
                continue
            if not ID_PATTERN.fullmatch(tid):
                errors.append(f"Invalid ID '{tid}'.")
                continue
            if tid in new:
                errors.append(f"Duplicate ID '{tid}'.")
                continue
            counts = {c: int(r[f"n:{c}"]) for c in cat_ids if pd.notna(r[f"n:{c}"]) and int(r[f"n:{c}"]) > 0}
            if not counts:
                errors.append(f"Node type '{tid}' needs at least one compartment.")
                continue
            new[tid] = {"name": str(r["Name"]).strip() or tid, "sublocations": sublocations_from_counts(counts)}
        if "standard" not in new:
            errors.append("The default node type 'standard' cannot be removed.")
        for tid in types:
            if tid not in new and usage.get(tid, 0):
                errors.append(f"Node type '{tid}' is still assigned to {usage[tid]} node(s) – reassign them first.")
        if errors:
            st.error("\n".join(f"- {e}" for e in errors))
        else:
            mapping["location_categories"] = new
            save(mapping)
            st.rerun()

    # ---- 3. assignment of many nodes at once
    st.markdown("**3. Assign a node type to many shelf nodes**")
    type_ids = list(types)
    if not shelf_nodes:
        st.info("This layout has no shelf nodes.")
        return
    cols_available = sorted({layout.meta[n]["column"] + 1 for n in shelf_nodes})
    rows_available = sorted({layout.meta[n]["pos"] + 1 for n in shelf_nodes})
    f1, f2 = st.columns(2)
    sel_cols = f1.multiselect("Shelf columns (A1, A2, …)", cols_available, default=cols_available,
                              key="compartment_assign_cols")
    lo, hi = f2.select_slider("Rows", options=rows_available, value=(rows_available[0], rows_available[-1]),
                              key="compartment_assign_rows")
    explicit = st.multiselect("…or pick individual nodes (overrides the filters above)", shelf_nodes,
                              key="compartment_assign_nodes")
    only_type = st.selectbox("Only nodes that currently have type", ["(any)"] + type_ids,
                             key="compartment_assign_only")
    assigned = mapping["location_category_assignments"]
    if explicit:
        targets = list(explicit)
    else:
        targets = [n for n in shelf_nodes
                   if layout.meta[n]["column"] + 1 in sel_cols and lo <= layout.meta[n]["pos"] + 1 <= hi]
    if only_type != "(any)":
        targets = [n for n in targets if assigned.get(n, "standard") == only_type]
    a1, a2 = st.columns([2, 1])
    new_type = a1.selectbox("Node type to assign", type_ids, key="compartment_assign_type",
                            format_func=lambda t: f"{t} – {types[t].get('name', t)}")
    a2.metric("Nodes selected", len(targets))
    if st.button(f"Assign '{new_type}' to {len(targets)} node(s)", key="compartment_assign_go",
                 disabled=not targets):
        assign_type(mapping, targets, new_type)
        save(mapping)
        st.rerun()

    if st.checkbox("Edit assignment per node", key="compartment_per_node"):
        node_df = pd.DataFrame({"Shelf node": shelf_nodes,
                                "Node type": [assigned.get(n, "standard") for n in shelf_nodes]})
        node_edit = st.data_editor(node_df, key="compartment_node_table", hide_index=True, height=300,
                                   width="stretch", disabled=["Shelf node"], num_rows="fixed",
                                   column_config={"Node type": st.column_config.SelectboxColumn(options=type_ids,
                                                                                               required=True)})
        if st.button("Apply per-node assignments", key="compartment_node_apply"):
            for tid in type_ids:
                assign_type(mapping, list(node_edit.loc[node_edit["Node type"] == tid, "Shelf node"]), tid)
            save(mapping)
            st.rerun()

    # ---- summary
    total = sum(len(types.get(assigned.get(n, "standard"), types["standard"]).get("sublocations", []))
                for n in shelf_nodes)
    summary = pd.DataFrame([{"Node type": t, "Name": types[t].get("name", t), "Nodes": usage.get(t, 0),
                             "Compartments per node": len(types[t].get("sublocations", [])),
                             "Compartments total": usage.get(t, 0) * len(types[t].get("sublocations", []))}
                            for t in type_ids])
    st.dataframe(summary, hide_index=True, width="stretch")
    msg = f"{total} compartments on {len(shelf_nodes)} shelf nodes (one SKU each)"
    if n_skus:
        msg += f" · workload has {n_skus} SKUs (racking and oversize SKUs do not need shelf compartments)"
    st.caption(msg)
