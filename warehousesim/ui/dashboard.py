"""Streamlit dashboard:  streamlit run warehousesim/ui/dashboard.py"""
from __future__ import annotations

import itertools

import pandas as pd
import plotly.express as px
import streamlit as st

from warehousesim.analysis.kpis import kpis, order_table, queue_series, worker_table
from warehousesim.api import run
from warehousesim.data.synthetic import DAY, generate
from warehousesim.model.layout import (DEFAULT_PLAN_METRES_PER_PIXEL, PLAN_HEIGHT_PX,
                                       PLAN_REFERENCE_METRES, PLAN_REFERENCE_PIXELS,
                                       Layout, interpolate_nodes, plan_edge_distance_m)
from warehousesim.config import SCENARIO_DIR, apply_overrides, crew_from, dump_yaml, list_scenarios, save_scenario
from warehousesim.scenarios import Scenario
from warehousesim.strategies import REGISTRY
from warehousesim.ui.figures import warehouse_figure
from warehousesim.ui.replay import Replay

st.set_page_config(page_title="Warehouse Simulation", layout="wide")
st.title("Warehouse Simulation")
run_info = st.empty()          # one-line summary of the scenario that is currently simulated (filled below)


@st.cache_resource
def _layout(cfg_json: str) -> Layout:
    return Layout(Scenario.model_validate_json(cfg_json).layout)


@st.cache_data(show_spinner="Generating synthetic data …")
def _workload(cfg_json: str):
    sc = Scenario.model_validate_json(cfg_json)
    return generate(sc.workload, sc.seed)


@st.cache_data(show_spinner="Running simulation …")
def _run(cfg_json: str):
    sc = Scenario.model_validate_json(cfg_json)
    wl = _workload(Scenario(workload=sc.workload, seed=sc.seed).model_dump_json())
    ev, wh = run(sc, wl, _layout(cfg_json))
    return ev, wh.t_end


def _name_of(spec) -> str:
    return spec if isinstance(spec, str) else spec["name"]


tab_par, tab_kpi, tab_anim, tab_insp, tab_cmp, tab_exp, tab_lay, tab_real = st.tabs(
    ["Parameters", "KPIs", "2D view", "Inspection", "Strategy comparison", "Experiments", "Layout", "Real data"])

with tab_par:
    files = list_scenarios()
    top = st.columns([1, 2])
    name = top[0].selectbox("Scenario file (defaults)", files,
                            index=files.index("baseline") if "baseline" in files else 0)
    top[1].caption("The controls start with the values from the file; every change re-runs the simulation and "
                   "updates all other tabs. Any other parameter can be set under 'Advanced (YAML)' below. "
                   "Order: file → controls → advanced overrides.")
    base = Scenario.from_yaml(SCENARIO_DIR / f"{name}.yaml")
    sc = base.model_copy(deep=True)
    k = lambda x: f"{x}@{name}"  # noqa: E731  widget keys per file -> switching file resets the controls

    col_wl, col_staff, col_strat = st.columns(3, gap="large")
    with col_wl:
        st.subheader("Workload")
        sc.workload.days = st.slider("Days", 1, max(60, base.workload.days), base.workload.days, key=k("days"))
        sc.workload.orders = st.slider("Orders (total)", 100, max(20_000, base.workload.orders), base.workload.orders,
                                       step=100, key=k("orders"))
        sc.workload.skus = st.slider("Articles (SKUs)", 100, max(6000, base.workload.skus), base.workload.skus,
                                     step=100, key=k("skus"))
        sc.seed = int(st.number_input("Seed", 1, 99999, base.seed, key=k("seed")))

    with col_staff:
        st.subheader("Staff per shift (early/late)")
        p0, d0, k0, r0 = crew_from(base)
        pickers = st.slider("Pickers", 1, max(10, p0), max(1, p0), key=k("pickers"))
        drivers = st.slider("Forklift drivers", 1, max(5, d0), max(1, d0), key=k("drivers"))
        packers = st.slider("Packers", 1, max(8, k0), max(1, k0), key=k("packers"))
        receivers = st.slider("Receiving (depalletizing/Shelf)", 1, max(6, r0), max(1, r0), key=k("receivers"))
        if (pickers, drivers, packers, receivers) != (max(1, p0), max(1, d0), max(1, k0), max(1, r0)):  # only if changed
            sc = sc.with_staffing(pickers, drivers, packers, receivers)
        st.subheader("Resources")
        sc.forklifts = st.slider("Forklifts (vehicles)", 1, max(6, base.forklifts), base.forklifts, key=k("forklifts"))
        sc.aisle_capacity = st.slider("People per aisle (0 = unlimited)", 0, max(4, base.aisle_capacity),
                                      base.aisle_capacity, key=k("aislecap"))
        sc.pack_stations = st.slider("Pack stations", 1, max(8, base.pack_stations), base.pack_stations,
                                     key=k("stations"))

    with col_strat:
        st.subheader("Strategies")
        for cat, label in [("putaway", "Putaway"), ("dispatching", "Dispatching"), ("release", "Order release"),
                           ("routing", "Pick routing"), ("replenishment", "Replenishment")]:
            cur = getattr(base.strategies, cat)
            opts = [n for n in REGISTRY[cat] if n != "replay" or _name_of(cur) == "replay"]
            pick = st.selectbox(label, opts, index=opts.index(_name_of(cur)) if _name_of(cur) in opts else 0,
                                key=k(cat))
            if pick != _name_of(cur):                    # keep file parameters (e.g. batch size) unless changed
                setattr(sc.strategies, cat, pick)
        if _name_of(sc.strategies.release) == "wave":
            iv = sc.strategies.release.get("interval_min", 60) if isinstance(sc.strategies.release, dict) else 60
            sc.strategies.release = {"name": "wave",
                                     "interval_min": st.slider("Wave interval (min)", 10, 240, int(iv), key=k("wave"))}

    col_lay, col_dis = st.columns(2, gap="large")
    with col_lay.expander("Layout"):
        if sc.layout.building_plan:
            st.caption("Building floor plan as background (12 shelf columns × 22 positions). Aisles and positions are "
                       "fixed by the plan; edit node positions and the walking graph in the '2D view' tab.")
        else:
            sc.layout.aisles = st.slider("Aisles", 4, max(16, base.layout.aisles), base.layout.aisles, key=k("aisles"))
            sc.layout.positions = st.slider("Positions per aisle", 10, max(40, base.layout.positions),
                                            base.layout.positions, key=k("positions"))
    d0_ = base.disruptions
    with col_dis.expander("Disruptions"):
        sc.disruptions.absence_prob = st.slider("Absence per worker and day", 0.0, 0.5, float(d0_.absence_prob), 0.05,
                                                key=k("abs"))
        sc.disruptions.forklift_mtbf_h = float(st.slider("Forklift breakdown every … h (0 = off)", 0, 48,
                                                         int(d0_.forklift_mtbf_h), 4, key=k("fk")))
        sc.disruptions.surge_day = int(st.number_input("Demand surge on day (-1 = off)", -1, 60, int(d0_.surge_day),
                                                       key=k("sday")))
        sc.disruptions.surge_factor = st.slider("Surge factor", 1.0, 3.0, float(d0_.surge_factor), 0.25, key=k("sfac"))

    with st.expander("Advanced (YAML)"):
        st.caption("Override any parameter – enter only the keys you want to change. Names and defaults: see the "
                   "full configuration on the right or scenarios/baseline.yaml.")
        ov_l, ov_r = st.columns(2, gap="large")
        over = ov_l.text_area("Overrides", "", height=170, key=k("over"),
                              placeholder="layout:\n  oversize_nodes: 12\nworkload:\n  oversize_share: 0.05\ntimes:\n  pick_base: 25")
        try:
            sc = apply_overrides(sc, over)
        except Exception as e:                           # bad YAML / unknown key / wrong type
            ov_l.error(f"Invalid override – ignored:\n{e}")
        ov_l.download_button("Download as YAML", dump_yaml(sc), file_name=f"{sc.name}.yaml")
        save_as = ov_l.text_input("Save as scenario file", "", key=k("saveas"), placeholder="my_scenario")
        if ov_l.button("Save") and save_as.strip():
            ov_l.success(f"Saved: {save_scenario(sc, save_as)}")
        with ov_r.container(height=420):
            st.code(dump_yaml(sc), "yaml")

days = sc.workload.days
layout = _layout(sc.model_dump_json())
ev, horizon = _run(sc.model_dump_json())
K = kpis(ev, horizon)
run_info.caption(f"Scenario **{name}** · {days} days · {sc.workload.orders:,} orders · {sc.workload.skus:,} SKUs · "
                 f"seed {sc.seed} · putaway {_name_of(sc.strategies.putaway)} · "
                 f"dispatching {_name_of(sc.strategies.dispatching)} — change in the 'Parameters' tab")

with tab_kpi:
    c = st.columns(5)
    c[0].metric("Orders shipped", f"{K['orders_shipped']:,}", f"of {K['orders_arrived']:,}")
    c[1].metric("On-time rate", f"{K['on_time_rate']:.1%}")
    c[2].metric("Mean lead time", f"{K['lead_time_h_mean']:.1f} h", f"P95 {K['lead_time_h_p95']:.1f} h")
    c[3].metric("Distance walked", f"{K['walked_km_total']:.0f} km")
    c[4].metric("Short lines", K["lines_short"])
    wt = worker_table(ev, horizon)
    l, r = st.columns(2)
    ot = order_table(ev).dropna(subset=["shipped"])
    l.plotly_chart(px.histogram(ot, x="lead_h", nbins=48, title="Lead time per order (h)"),
                   width="stretch")
    r.plotly_chart(px.bar(wt.reset_index(), x="worker", y="utilization", color="role",
                          title="Utilization (relative to shift time)"), width="stretch")
    q = queue_series(ev)
    st.plotly_chart(px.line(q.reset_index(), x="bin", y=list(q.columns),
                            title="Open tasks (queues)").update_xaxes(title="Seconds"),
                    width="stretch")
    c2 = st.columns(4)
    c2[0].metric("Waiting time in aisles", f"{K['aisle_wait_h_total']:.1f} h")
    c2[1].metric("Waiting time at pack stations", f"{K['pack_wait_h_total']:.1f} h")
    c2[2].metric("Replenishment tasks", K["replenishments"])
    c2[3].metric("Mean putaway waiting time", f"{K['putaway_wait_min_mean']/60:.1f} h")
    st.dataframe(wt.round(3))

with tab_anim:
    st.caption("Building floor plan with walking nodes (blue), shelf nodes (orange), zones, shelf fill level and "
               "workers. Shelf and walking nodes are separate graph layers. Worker colours: blue picking, "
               "orange putaway, green packing, dark red Gitterboxen to production, purple returns, grey idle.")
    c = st.columns(4)
    day = c[0].number_input("Day", 0, days + 1, min(1, days))
    start_h = c[1].slider("Start (hour)", 0.0, 23.5, 8.0, 0.5)
    win = c[2].slider("Window (min)", 10, 240, 60, 10)
    step = c[3].slider("Frame interval (s)", 10, 120, 30, 10)
    t0 = day * DAY + start_h * 3600
    times = list(range(int(t0), int(t0 + win * 60), step))
    rp = Replay(ev, layout)
    view_mode = st.segmented_control("Layout view", ["Standard", "Detailed"], key="warehouse_layout_view")
    detailed_shelf_view = view_mode == "Detailed"
    shelf_sublocation_count = 2
    shelf_sublocation_dims_cm = [(100.0, 60.0, 66.0), (100.0, 60.0, 66.0)]

    if detailed_shelf_view:
        import json
        from pathlib import Path
        with st.expander("Detailed shelf sublocations", expanded=True):
            draft_path = Path(__file__).resolve().parents[2] / "assets" / "shelf_locations.draft.json"
            global_path = Path(__file__).resolve().parents[2] / "assets" / "shelf_locations.json"
            if "plan_location_calibration" in st.session_state:
                category_mapping = st.session_state.plan_location_calibration
            elif draft_path.exists():
                category_mapping = json.loads(draft_path.read_text(encoding="utf-8"))
            else:
                category_mapping = {}

            sublocation_categories = dict(category_mapping.setdefault("sublocation_categories", {
                "standard": {"name": "Standard", "width_cm": 100.0,
                             "length_cm": 60.0, "height_cm": 66.0}
            }))
            location_categories = dict(category_mapping.setdefault("location_categories", {
                "standard": {"name": "Standard", "sublocations": [
                    {"category": "standard", "overrides": {}},
                    {"category": "standard", "overrides": {}},
                ]}
            }))
            assignments = dict(category_mapping.setdefault("location_category_assignments", {}))
            overrides = dict(category_mapping.setdefault("location_sublocation_overrides", {}))

            subcategory_rows = []
            for category_id, category in sublocation_categories.items():
                subcategory_rows.append({
                    "Category ID": category_id,
                    "Name": category.get("name", category_id),
                    "Width cm": float(category.get("width_cm", 100.0)),
                    "Length cm": float(category.get("length_cm", 60.0)),
                    "Height cm": float(category.get("height_cm", 66.0)),
                })
            subcategory_editor = st.data_editor(
                pd.DataFrame(subcategory_rows), key="sublocation_category_editor",
                hide_index=True, width="stretch", num_rows="dynamic",
                column_config={
                    "Category ID": st.column_config.TextColumn(required=True),
                    "Name": st.column_config.TextColumn(required=True),
                    "Width cm": st.column_config.NumberColumn(min_value=1.0, step=1.0),
                    "Length cm": st.column_config.NumberColumn(min_value=1.0, step=1.0),
                    "Height cm": st.column_config.NumberColumn(min_value=1.0, step=1.0),
                })

            location_category_rows = []
            for category_id, category in location_categories.items():
                template = ",".join(
                    item if isinstance(item, str) else item.get("category", "standard")
                    for item in category.get("sublocations", [])
                )
                location_category_rows.append({
                    "Location category ID": category_id,
                    "Name": category.get("name", category_id),
                    "Sublocation category IDs": template,
                })
            location_category_editor = st.data_editor(
                pd.DataFrame(location_category_rows), key="location_category_editor",
                hide_index=True, width="stretch", num_rows="dynamic",
                column_config={
                    "Location category ID": st.column_config.TextColumn(required=True),
                    "Name": st.column_config.TextColumn(required=True),
                    "Sublocation category IDs": st.column_config.TextColumn(
                        help="Comma-separated sublocation category IDs. Order defines sublocation order."),
                })

            shelf_names = [name for name in layout.names if layout.meta[name]["zone"] == "storage"]
            location_ids = list(location_categories)
            assignment_rows = []
            for shelf_name in shelf_names:
                assignment_rows.append({
                    "Shelf location": shelf_name,
                    "Location category": assignments.get(shelf_name, "standard"),
                    "Similar to location": "",
                })
            assignment_editor = st.data_editor(
                pd.DataFrame(assignment_rows), key="location_category_assignment_editor",
                hide_index=True, height=260, width="stretch", num_rows="fixed",
                disabled=["Shelf location"],
                column_config={
                    "Location category": st.column_config.SelectboxColumn(options=location_ids),
                    "Similar to location": st.column_config.SelectboxColumn(options=[""] + shelf_names),
                })

            override_rows = []
            subcategory_ids = list(sublocation_categories)
            for shelf_name in shelf_names:
                configured = overrides.get(shelf_name)
                if not isinstance(configured, list):
                    category_id = assignments.get(shelf_name, "standard")
                    category = location_categories.get(category_id, location_categories["standard"])
                    configured = []
                    for item in category.get("sublocations", []):
                        subcategory_id = item if isinstance(item, str) else item.get("category", "standard")
                        subcategory = sublocation_categories.get(subcategory_id,
                                                                  sublocation_categories.get("standard", {}))
                        configured.append({
                            "category": subcategory_id,
                            "width_cm": subcategory.get("width_cm", 100.0),
                            "length_cm": subcategory.get("length_cm", 60.0),
                            "height_cm": subcategory.get("height_cm", 66.0),
                        })
                for sublocation_index, item in enumerate(configured, start=1):
                    override_rows.append({
                        "Shelf location": shelf_name,
                        "Sublocation": sublocation_index,
                        "Category": item.get("category", "standard"),
                        "Width cm": float(item.get("width_cm", 100.0)),
                        "Length cm": float(item.get("length_cm", 60.0)),
                        "Height cm": float(item.get("height_cm", 66.0)),
                    })
            override_editor = st.data_editor(
                pd.DataFrame(override_rows), key="location_sublocation_override_editor",
                hide_index=True, height=300, width="stretch", num_rows="dynamic",
                disabled=["Shelf location", "Sublocation"],
                column_config={
                    "Category": st.column_config.SelectboxColumn(options=subcategory_ids),
                    "Width cm": st.column_config.NumberColumn(min_value=1.0, step=1.0),
                    "Length cm": st.column_config.NumberColumn(min_value=1.0, step=1.0),
                    "Height cm": st.column_config.NumberColumn(min_value=1.0, step=1.0),
                })

            if st.button("Save location and sublocation categories", key="save_location_categories"):
                subcategories = {}
                for _, row in subcategory_editor.iterrows():
                    category_id = str(row["Category ID"]).strip()
                    if not category_id:
                        continue
                    subcategories[category_id] = {
                        "name": str(row["Name"]).strip() or category_id,
                        "width_cm": float(row["Width cm"]),
                        "length_cm": float(row["Length cm"]),
                        "height_cm": float(row["Height cm"]),
                    }

                location_category_map = {}
                for _, row in location_category_editor.iterrows():
                    category_id = str(row["Location category ID"]).strip()
                    if not category_id:
                        continue
                    template_ids = [item.strip() for item in str(row["Sublocation category IDs"]).split(",")
                                    if item.strip()]
                    location_category_map[category_id] = {
                        "name": str(row["Name"]).strip() or category_id,
                        "sublocations": [
                            {"category": template_id if template_id in subcategories else "standard",
                             "overrides": {}}
                            for template_id in template_ids
                        ] or [{"category": "standard", "overrides": {}}],
                    }

                assignment_map = {}
                assignment_lookup = {
                    row["Shelf location"]: row["Location category"]
                    for _, row in assignment_editor.iterrows()
                }
                for _, row in assignment_editor.iterrows():
                    location_name = row["Shelf location"]
                    similar_location = str(row["Similar to location"]).strip()
                    if similar_location:
                        assignment_map[location_name] = assignment_lookup.get(similar_location, "standard")
                    else:
                        assignment_map[location_name] = str(row["Location category"])

                override_map = {}
                for _, row in override_editor.iterrows():
                    location_name = str(row["Shelf location"])
                    override_map.setdefault(location_name, []).append({
                        "category": str(row["Category"]),
                        "width_cm": float(row["Width cm"]),
                        "length_cm": float(row["Length cm"]),
                        "height_cm": float(row["Height cm"]),
                    })

                if "standard" not in subcategories:
                    subcategories["standard"] = {"name": "Standard", "width_cm": 100.0,
                                                  "length_cm": 60.0, "height_cm": 66.0}
                if "standard" not in location_category_map:
                    location_category_map["standard"] = {
                        "name": "Standard", "sublocations": [
                            {"category": "standard", "overrides": {}},
                            {"category": "standard", "overrides": {}},
                        ]}

                category_mapping["sublocation_categories"] = subcategories
                category_mapping["location_categories"] = location_category_map
                category_mapping["location_category_assignments"] = assignment_map
                category_mapping["location_sublocation_overrides"] = override_map
                serialized = json.dumps(category_mapping, indent=2)
                draft_path.write_text(serialized, encoding="utf-8")
                global_path.write_text(serialized, encoding="utf-8")
                st.session_state["plan_location_calibration"] = category_mapping
                st.cache_resource.clear()
                st.session_state.clear()
                st.rerun()

            shelf_sublocation_count = 2
            shelf_sublocation_dims_cm = [(100.0, 60.0, 66.0), (100.0, 60.0, 66.0)]

    st.plotly_chart(warehouse_figure(
        rp, [float(t) for t in times],
        detailed_shelf_view=detailed_shelf_view,
        shelf_sublocation_count=shelf_sublocation_count,
        shelf_sublocation_dims_cm=shelf_sublocation_dims_cm,
    ), width="stretch")

    with st.expander("Calibrate shelf and walking positions"):
        import json
        from pathlib import Path
        import plotly.graph_objects as go

        st.caption("Coordinate system: origin bottom left (0, 0); X to the right, Y upwards. "
                   f"PDF scale: {PLAN_REFERENCE_METRES:.0f} m = {PLAN_REFERENCE_PIXELS:.0f} px "
                   f"({DEFAULT_PLAN_METRES_PER_PIXEL:.6f} m/px).")
        plan_path = Path(__file__).resolve().parents[2] / "assets" / "warehouse_layout.png"
        if not plan_path.exists():                       # generic sketch (tools/make_layout_sketch.py) as fallback
            plan_path = plan_path.with_name("warehouse_layout_sketch.png")
        shelf_candidates = [n for n in layout.names if layout.meta[n]["zone"] == "storage"]
        walking_candidates = [n for n in layout.names if layout.meta[n]["zone"] in ("walking", "crossaisle")]
        zone_candidates = [n for n in layout.names if layout.meta[n]["zone"] in
                           ("inbound", "packing", "outbound", "returns", "gitterbox", "production")]

        method = st.radio("Calibration mode", ["Shelf row", "Walking row", "Multiple nodes", "Single node"], horizontal=True)
        draft_path = plan_path.parent / "shelf_locations.draft.json"
        if "plan_location_calibration" not in st.session_state:
            if draft_path.exists():
                st.session_state.plan_location_calibration = json.loads(draft_path.read_text(encoding="utf-8"))
            else:
                st.session_state.plan_location_calibration = {"shelf_locations": {}, "walking_locations": {}}
            if st.session_state.plan_location_calibration.get("coordinate_origin") != "bottom-left":
                for mapping_key in ("shelf_locations", "walking_locations", "zone_locations"):
                    st.session_state.plan_location_calibration[mapping_key] = {
                        name: [float(point[0]), PLAN_HEIGHT_PX - float(point[1])]
                        for name, point in st.session_state.plan_location_calibration.get(mapping_key, {}).items()
                    }
                st.session_state.plan_location_calibration["coordinate_origin"] = "bottom-left"
            st.session_state.plan_location_calibration.setdefault(
                "plan_metres_per_pixel", DEFAULT_PLAN_METRES_PER_PIXEL)
            draft_path.write_text(json.dumps(st.session_state.plan_location_calibration, indent=2), encoding="utf-8")
        mapping = st.session_state.plan_location_calibration
        mapping.setdefault("custom_nodes", {})
        mapping.setdefault("deleted_nodes", [])
        mapping.setdefault("zone_locations", {})

        with st.form("delete_node_form"):
            import networkx as nx
            st.markdown("**Delete node**")
            delete_kind = st.segmented_control("Node type to delete", ["Walking", "Shelf"], key="delete_node_kind")
            delete_candidates = walking_candidates if delete_kind == "Walking" else shelf_candidates
            node_to_delete = st.selectbox("Node", delete_candidates, key="node_to_delete")
            cascade_count = 0
            if delete_kind == "Walking" and node_to_delete in layout.graph:
                cascade_count = sum(layout.meta[n]["zone"] == "storage" for n in layout.graph.neighbors(node_to_delete))
            st.caption(f"Deleting also removes {cascade_count} directly attached shelf nodes."
                       if cascade_count else "The node is removed from the coordinates, the graph and the simulation.")
            confirm_delete = st.checkbox(f"Really delete {node_to_delete}", key="confirm_node_delete")
            delete_submitted = st.form_submit_button("Delete node")
        if delete_submitted:
            if not confirm_delete:
                st.error("Please confirm the deletion.")
            else:
                remaining_walkers = [name for name in walking_candidates if name != node_to_delete]
                if delete_kind == "Walking":
                    candidate_graph = nx.Graph()
                    candidate_graph.add_nodes_from(remaining_walkers)
                    candidate_graph.add_edges_from(
                        (a, b) for a, b in layout.graph.edges
                        if a in remaining_walkers and b in remaining_walkers)
                    if len(remaining_walkers) > 1 and not nx.is_connected(candidate_graph):
                        st.error("This walking node cannot be deleted: the walking graph would be split.")
                        st.stop()

                deleted = set(mapping["deleted_nodes"])
                deleted.add(node_to_delete)
                if delete_kind == "Walking" and node_to_delete in layout.graph:
                    deleted.update(
                        name for name in layout.graph.neighbors(node_to_delete)
                        if layout.meta[name]["zone"] == "storage"
                    )
                mapping["deleted_nodes"] = sorted(deleted)
                mapping["shelf_locations"].pop(node_to_delete, None)
                mapping["walking_locations"].pop(node_to_delete, None)
                for removed in list(deleted):
                    mapping["shelf_locations"].pop(removed, None)
                    mapping["walking_locations"].pop(removed, None)
                if "graph_edges" in mapping:
                    mapping["graph_edges"] = [edge for edge in mapping["graph_edges"]
                                              if edge["from"] not in deleted and edge["to"] not in deleted]
                serialized = json.dumps(mapping, indent=2)
                draft_path.write_text(serialized, encoding="utf-8")
                (plan_path.parent / "shelf_locations.json").write_text(serialized, encoding="utf-8")
                st.cache_data.clear()
                st.cache_resource.clear()
                st.session_state.pop("plan_location_calibration", None)
                st.rerun()

        with st.form("add_custom_walking_node", clear_on_submit=True):
            st.markdown("**Add a new walking node**")
            add_id, add_attach = st.columns(2)
            suggested_number = len(mapping["custom_nodes"]) + 1
            new_node_id = add_id.text_input("Node ID", value=f"CUSTOM_W{suggested_number}")
            attach_node = add_attach.selectbox("Connect to", walking_candidates)
            add_x, add_y = st.columns(2)
            new_node_x = add_x.number_input("X", min_value=0.0, max_value=3370.0, value=0.0, step=1.0,
                                            key="new_walking_node_x")
            new_node_y = add_y.number_input("Y", min_value=0.0, max_value=2384.0, value=0.0, step=1.0,
                                            key="new_walking_node_y")
            add_node_submitted = st.form_submit_button("Add walking node")
        if add_node_submitted:
            import re
            node_name = new_node_id.strip()
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", node_name):
                st.error("The node ID must start with a letter and must not contain spaces.")
            elif node_name in layout.names or node_name in mapping["custom_nodes"]:
                st.error(f"Node {node_name} already exists.")
            else:
                mapping["custom_nodes"][node_name] = {"type": "walking"}
                mapping.setdefault("walking_locations", {})[node_name] = [float(new_node_x), float(new_node_y)]
                graph_edges = mapping.get("graph_edges")
                if graph_edges is None:
                    graph_edges = [
                        {"from": a, "to": b, "distance_m": float(layout.graph.edges[a, b]["w"])}
                        for a, b in layout.graph.edges
                        if layout.meta[a]["zone"] != "storage" and layout.meta[b]["zone"] != "storage"
                    ]
                graph_edges = list(graph_edges)
                graph_edges.append({"from": attach_node, "to": node_name})
                mapping["graph_edges"] = graph_edges
                serialized = json.dumps(mapping, indent=2)
                draft_path.write_text(serialized, encoding="utf-8")
                (plan_path.parent / "shelf_locations.json").write_text(serialized, encoding="utf-8")
                st.cache_data.clear()
                st.cache_resource.clear()
                st.session_state.pop("plan_location_calibration", None)
                st.rerun()

        @st.fragment
        def coordinate_editor():
            st.markdown("**Edit all calibration coordinates**")
            filter_col1, filter_col2 = st.columns([2, 1])
            node_search = filter_col1.text_input("Search node", placeholder="e.g. W1_7 or CUSTOM_W1",
                                                 key="coordinate_node_search")
            node_filter = filter_col2.selectbox("Filter node type", ["All", "Shelf", "Walking", "Zone"],
                                                key="coordinate_node_type_filter")
            coordinate_rows = []
            for kind, mapping_key, names in (
                ("Shelf", "shelf_locations", shelf_candidates),
                ("Walking", "walking_locations", walking_candidates),
                ("Zone", "zone_locations", zone_candidates),
            ):
                if node_filter != "All" and kind != node_filter:
                    continue
                for node_name in names:
                    if node_search and node_search.strip().lower() not in node_name.lower():
                        continue
                    point = mapping[mapping_key].get(node_name, [0.0, 0.0])
                    coordinate_rows.append({
                        "Node type": kind, "Node ID": node_name,
                        "X": float(point[0]), "Y": float(point[1]),
                    })
            coordinate_df = pd.DataFrame(coordinate_rows)
            edited_coordinates = st.data_editor(
                coordinate_df, key="all_calibration_coordinates", height=420,
                width="stretch", hide_index=True, num_rows="fixed",
                disabled=["Node type", "Node ID"],
                column_config={
                    "X": st.column_config.NumberColumn("X", min_value=0.0, max_value=3370.0, step=1.0),
                    "Y": st.column_config.NumberColumn("Y", min_value=0.0, max_value=2384.0, step=1.0),
                })
            st.caption("Edit all rows you need directly in the table, then apply once.")
            if st.button("Apply changes", key="apply_all_coordinate_edits"):
                for _, row in edited_coordinates.iterrows():
                    mapping_key = {
                        "Shelf": "shelf_locations",
                        "Walking": "walking_locations",
                        "Zone": "zone_locations",
                    }[row["Node type"]]
                    mapping[mapping_key][row["Node ID"]] = [float(row["X"]), float(row["Y"])]
                draft_path.write_text(json.dumps(mapping, indent=2), encoding="utf-8")
                st.success("Coordinates applied")

            cal_fragment = go.Figure()
            if plan_path.exists():
                import base64
                data = base64.b64encode(plan_path.read_bytes()).decode("ascii")
                cal_fragment.add_layout_image(dict(source=f"data:image/png;base64,{data}", x=0, y=PLAN_HEIGHT_PX,
                                                   sizex=3370, sizey=2384, xref="x", yref="y",
                                                   xanchor="left", yanchor="top", sizing="stretch", layer="below"))
            grid_x = list(range(0, 3371, 8))
            grid_y = list(range(0, 2385, 8))
            cal_fragment.add_trace(go.Scattergl(
                x=[x for x in grid_x for _ in grid_y], y=[y for _ in grid_x for y in grid_y],
                mode="markers", marker=dict(size=8, color="rgba(0,0,0,0.01)"),
                hovertemplate="x=%{x}, y=%{y}<extra></extra>", name="Click coordinates"))
            for key, color, label in (("shelf_locations", "#e8710a", "Saved shelves"),
                                      ("walking_locations", "#1a73e8", "Saved walking nodes"),
                                      ("zone_locations", "#188038", "Saved zone nodes")):
                saved = mapping[key]
                if saved:
                    cal_fragment.add_trace(go.Scatter(
                        x=[point[0] for point in saved.values()], y=[point[1] for point in saved.values()],
                        text=list(saved), mode="markers+text", textposition="top center",
                        marker=dict(size=7, color=color), name=label))
            cal_fragment.update_layout(
                uirevision="warehouse-calibration-v2-bottom-left", height=620,
                margin=dict(l=58, r=12, t=28, b=52), plot_bgcolor="rgba(255,255,255,0)",
                xaxis=dict(title="X (px)", range=[0, 3370], scaleanchor="y", constrain="domain", visible=True,
                           tick0=0, dtick=100, showgrid=True, gridcolor="rgba(40,50,60,0.30)", gridwidth=1,
                           minor=dict(dtick=50, tick0=0, showgrid=True, gridcolor="rgba(40,50,60,0.12)"),
                           zeroline=False, ticks="outside"),
                yaxis=dict(title="Y (px)", range=[0, PLAN_HEIGHT_PX], visible=True, tick0=0, dtick=100, showgrid=True,
                           gridcolor="rgba(40,50,60,0.30)", gridwidth=1,
                           minor=dict(dtick=50, tick0=0, showgrid=True, gridcolor="rgba(40,50,60,0.12)"),
                           zeroline=False, ticks="outside"))
            cal_fragment_event = st.plotly_chart(
                cal_fragment, width="stretch", height=620, key="plan_calibration_fragment",
                on_select="rerun", selection_mode="points",
                config={"scrollZoom": True, "doubleClick": "reset", "displaylogo": False})
            points = getattr(getattr(cal_fragment_event, "selection", None), "points", [])
            if points:
                p = points[-1]
                st.session_state.calibration_selected_xy = (round(float(p["x"])), round(float(p["y"])))

        coordinate_editor()
        st.html("""
        <script>
        (() => {
          const key = 'warehouse-calibration-viewport-v5-bottom-left';
          let activePlot = null;

          const findPlot = () => [...document.querySelectorAll('.js-plotly-plot')]
            .reverse().find(p => p.layout?.xaxis?.title?.text === 'X (px)');

          const saveView = () => {
            if (!activePlot) return;
            const xr = activePlot.layout?.xaxis?.range;
            const yr = activePlot.layout?.yaxis?.range;
            if (xr?.length === 2 && yr?.length === 2) {
              sessionStorage.setItem(key, JSON.stringify({xr, yr}));
            }
          };

          const attach = () => {
            const plot = findPlot();
            if (!plot || plot === activePlot) return;
            activePlot = plot;
            plot.on && plot.on('plotly_relayout', saveView);
            const saved = sessionStorage.getItem(key);
            if (saved && window.Plotly) {
              try {
                const view = JSON.parse(saved);
                const restore = () => window.Plotly.relayout(plot, {
                  'xaxis.range': view.xr,
                  'yaxis.range': view.yr,
                  'xaxis.autorange': false,
                  'yaxis.autorange': false
                });
                restore();
                setTimeout(restore, 50);
                setTimeout(restore, 250);
              } catch (_) {}
            }
          };

          attach();
          const observer = new MutationObserver(() => attach());
          observer.observe(document.documentElement, {childList: true, subtree: true});
        })();
        </script>
        """, unsafe_allow_javascript=True)

        st.session_state.setdefault("plan_location_calibration", {"shelf_locations": {}, "walking_locations": {}})
        mapping = st.session_state.plan_location_calibration

        def save_calibration_draft():
            draft_path.write_text(json.dumps(mapping, indent=2), encoding="utf-8")
        selected_xy = st.session_state.get("calibration_selected_xy")
        if selected_xy:
            st.info(f"Selected image coordinate: ({selected_xy[0]}, {selected_xy[1]})")

        if method == "Shelf row":
            shelf_columns = sorted({layout.meta[n]["column"] + 1 for n in shelf_candidates})
            column = st.selectbox("Shelf aisle", shelf_columns)
            nodes = [n for n in shelf_candidates if layout.meta[n]["column"] + 1 == column]
            nodes = sorted(nodes, key=lambda n: layout.meta[n]["pos"])
            start_x = st.number_input("Start X", min_value=0.0, max_value=3370.0,
                                      value=float(st.session_state.get("cal_start", (nodes[0], (0.0, 0.0)))[1][0]),
                                      key="shelf_start_x")
            start_y = st.number_input("Start Y", min_value=0.0, max_value=2384.0,
                                      value=float(st.session_state.get("cal_start", (nodes[0], (0.0, 0.0)))[1][1]),
                                      key="shelf_start_y")
            end_x = st.number_input("End X", min_value=0.0, max_value=3370.0,
                                    value=float(st.session_state.get("cal_end", (nodes[-1], (0.0, 0.0)))[1][0]),
                                    key="shelf_end_x")
            end_y = st.number_input("End Y", min_value=0.0, max_value=2384.0,
                                    value=float(st.session_state.get("cal_end", (nodes[-1], (0.0, 0.0)))[1][1]),
                                    key="shelf_end_y")
            if st.button("Set coordinates as start"):
                st.session_state.cal_start = (nodes[0], (float(start_x), float(start_y)))
                save_calibration_draft()
            if st.button("Set coordinates as end"):
                st.session_state.cal_end = (nodes[-1], (float(end_x), float(end_y)))
                save_calibration_draft()
            if st.button("Use selected point as start"):
                if selected_xy:
                    st.session_state.cal_start = (nodes[0], selected_xy)
                    save_calibration_draft()
                    st.success(f"Start set: {nodes[0]}")
            if st.button("Use selected point as end"):
                if selected_xy:
                    st.session_state.cal_end = (nodes[-1], selected_xy)
                    save_calibration_draft()
                    st.success(f"End set: {nodes[-1]}")
            if st.button("Distribute row automatically"):
                start = st.session_state.get("cal_start")
                end = st.session_state.get("cal_end")
                if start and end:
                    updated = interpolate_nodes(layout, mapping, nodes, start[0], end[0], start[1], end[1], "shelf_locations")
                    save_calibration_draft()
                    st.success(f"{len(updated)} shelf nodes distributed automatically")
                else:
                    st.warning("Please mark the start and end point first.")

        elif method == "Walking row":
            walking_aisles = sorted({layout.meta[n]["aisle"] + 1 for n in walking_candidates if layout.meta[n]["zone"] == "walking"})
            aisle = st.selectbox("Walking aisle", walking_aisles)
            nodes = [n for n in walking_candidates if layout.meta[n]["zone"] == "walking" and layout.meta[n]["aisle"] + 1 == aisle]
            nodes = sorted(nodes, key=lambda n: layout.meta[n]["pos"])
            walk_start_x = st.number_input("Walking start X", min_value=0.0, max_value=3370.0,
                                           value=float(st.session_state.get("cal_start", (nodes[0], (0.0, 0.0)))[1][0]),
                                           key="walk_start_x")
            walk_start_y = st.number_input("Walking start Y", min_value=0.0, max_value=2384.0,
                                           value=float(st.session_state.get("cal_start", (nodes[0], (0.0, 0.0)))[1][1]),
                                           key="walk_start_y")
            walk_end_x = st.number_input("Walking end X", min_value=0.0, max_value=3370.0,
                                         value=float(st.session_state.get("cal_end", (nodes[-1], (0.0, 0.0)))[1][0]),
                                         key="walk_end_x")
            walk_end_y = st.number_input("Walking end Y", min_value=0.0, max_value=2384.0,
                                         value=float(st.session_state.get("cal_end", (nodes[-1], (0.0, 0.0)))[1][1]),
                                         key="walk_end_y")
            if st.button("Set walking coordinates as start"):
                st.session_state.cal_start = (nodes[0], (float(walk_start_x), float(walk_start_y)))
                save_calibration_draft()
            if st.button("Set walking coordinates as end"):
                st.session_state.cal_end = (nodes[-1], (float(walk_end_x), float(walk_end_y)))
                save_calibration_draft()
            if st.button("Use selected point as walking start"):
                if selected_xy:
                    st.session_state.cal_start = (nodes[0], selected_xy)
                    save_calibration_draft()
            if st.button("Use selected point as walking end"):
                if selected_xy:
                    st.session_state.cal_end = (nodes[-1], selected_xy)
                    save_calibration_draft()
            if st.button("Distribute walking row automatically"):
                start = st.session_state.get("cal_start")
                end = st.session_state.get("cal_end")
                if start and end:
                    updated = interpolate_nodes(layout, mapping, nodes, start[0], end[0], start[1], end[1], "walking_locations")
                    save_calibration_draft()
                    st.success(f"{len(updated)} walking nodes distributed automatically")

        elif method == "Multiple nodes":
            kind = st.segmented_control("Node type", ["Shelf", "Walking"])
            bulk_nodes = st.multiselect("Selected nodes", (shelf_candidates if kind == "Shelf" else walking_candidates))
            if st.button("Set all selected nodes"):
                if selected_xy and bulk_nodes:
                    key = "shelf_locations" if kind == "Shelf" else "walking_locations"
                    for name in bulk_nodes:
                        mapping[key][name] = list(selected_xy)
                    save_calibration_draft()
                    st.success(f"{len(bulk_nodes)} nodes set to the same position")

        else:
            kind = st.radio("Node type", ["Shelf", "Walking"], horizontal=True)
            candidates = shelf_candidates if kind == "Shelf" else walking_candidates
            node_id = st.selectbox("Node ID", candidates)
            if st.button("Set single node"):
                if selected_xy:
                    key = "shelf_locations" if kind == "Shelf" else "walking_locations"
                    mapping[key][node_id] = list(selected_xy)
                    save_calibration_draft()
                    st.success(f"{node_id}: {selected_xy} saved")

        shelf_done = len(mapping["shelf_locations"])
        walking_done = len(mapping["walking_locations"])
        shelf_total = sum(layout.meta[n]["zone"] == "storage" for n in layout.names)
        walking_total = sum(layout.meta[n]["zone"] in ("walking", "crossaisle") for n in layout.names)
        st.progress(min(1.0, shelf_done / shelf_total), text=f"Shelf nodes: {shelf_done}/{shelf_total}")
        st.progress(min(1.0, walking_done / walking_total), text=f"Walking nodes: {walking_done}/{walking_total}")
        st.download_button("Download positions", json.dumps(mapping, indent=2),
                           file_name="shelf_locations.json", mime="application/json")
        if st.button("Save as global layout file"):
            out = Path(__file__).resolve().parents[2] / "assets" / "shelf_locations.json"
            out.write_text(json.dumps(mapping, indent=2), encoding="utf-8")
            st.cache_resource.clear()
            st.success(f"Saved: {out}")

    with st.expander("Edit walking graph"):
        import networkx as nx

        walkable_nodes = [name for name in layout.names if layout.meta[name]["zone"] != "storage"]
        current_edges = [
            {"From": a, "To": b,
             "Distance_m": plan_edge_distance_m(mapping, a, b) or float(layout.graph.edges[a, b]["w"])}
            for a, b in layout.graph.edges
            if a in walkable_nodes and b in walkable_nodes
        ]
        current_edges.sort(key=lambda row: (row["From"], row["To"]))
        graph_df = pd.DataFrame(current_edges, columns=["From", "To", "Distance_m"])
        st.caption("Only walkable nodes can be edited; shelf access edges are protected. "
                   "The distance is calculated automatically from the PDF coordinates and the 45 m scale. "
                   "Delete a row = remove the connection; add a row = add a connection.")
        edited_graph = st.data_editor(
            graph_df, key="walkable_graph_edges", height=420, num_rows="dynamic",
            width="stretch", hide_index=True,
            column_config={
                "From": st.column_config.SelectboxColumn("From", options=walkable_nodes, required=True),
                "To": st.column_config.SelectboxColumn("To", options=walkable_nodes, required=True),
                "Distance_m": st.column_config.NumberColumn("Distance (m) – automatic", disabled=True,
                                                          format="%.2f"),
            })
        if st.button("Apply walking graph and restart simulation"):
            errors = []
            unique_edges = set()
            graph_edges = []
            for row_index, row in edited_graph.iterrows():
                a, b = row["From"], row["To"]
                if not a or not b or a not in walkable_nodes or b not in walkable_nodes:
                    errors.append(f"Row {row_index + 1}: choose valid nodes")
                    continue
                if a == b:
                    errors.append(f"Row {row_index + 1}: From and To must differ")
                    continue
                key = tuple(sorted((str(a), str(b))))
                if key in unique_edges:
                    errors.append(f"Row {row_index + 1}: duplicate connection {a} - {b}")
                    continue
                unique_edges.add(key)
                distance = plan_edge_distance_m(mapping, str(a), str(b))
                if distance is None:
                    if layout.graph.has_edge(a, b):
                        distance = float(layout.graph.edges[a, b]["w"])
                    else:
                        errors.append(f"Row {row_index + 1}: coordinates required for {a} and {b}")
                        continue
                graph_edges.append({"from": str(a), "to": str(b), "distance_m": distance})

            candidate = nx.Graph()
            candidate.add_nodes_from(walkable_nodes)
            candidate.add_edges_from((edge["from"], edge["to"]) for edge in graph_edges)
            if not errors and not nx.is_connected(candidate):
                errors.append("The graph is not fully connected.")
            if errors:
                st.error("\n".join(f"- {error}" for error in errors))
            else:
                mapping["graph_edges"] = sorted(graph_edges, key=lambda edge: (edge["from"], edge["to"]))
                mapping["coordinate_origin"] = "bottom-left"
                mapping["plan_metres_per_pixel"] = float(mapping.get(
                    "plan_metres_per_pixel", DEFAULT_PLAN_METRES_PER_PIXEL))
                draft_path = Path(__file__).resolve().parents[2] / "assets" / "shelf_locations.draft.json"
                global_path = Path(__file__).resolve().parents[2] / "assets" / "shelf_locations.json"
                serialized = json.dumps(mapping, indent=2)
                draft_path.write_text(serialized, encoding="utf-8")
                global_path.write_text(serialized, encoding="utf-8")
                st.cache_data.clear()
                st.cache_resource.clear()
                st.session_state.clear()
                st.rerun()

with tab_cmp:
    st.caption("Same data and random numbers for all variants (fair comparison). Other settings come from the Parameters tab.")
    pa = st.multiselect("Putaway", list(REGISTRY["putaway"]), ["random", "nearest", "abc"])
    di = st.multiselect("Dispatching", list(REGISTRY["dispatching"]), ["fifo", "nearest", "edd"])
    ro = st.multiselect("Pick routing", list(REGISTRY["routing"]), ["nearest_neighbor"])
    if st.button("Start comparison") and pa and di and ro:
        rows, prog = [], st.progress(0.0)
        combos = list(itertools.product(pa, di, ro))
        for i, (p_, d_, r_) in enumerate(combos):
            s2 = sc.model_copy(deep=True)
            s2.strategies.putaway, s2.strategies.dispatching, s2.strategies.routing = p_, d_, r_
            e2, h2 = _run(s2.model_dump_json())
            rows.append({"putaway": p_, "dispatching": d_, "routing": r_, **kpis(e2, h2)})
            prog.progress((i + 1) / len(combos))
        st.session_state["cmp"] = pd.DataFrame(rows)
    if "cmp" in st.session_state:
        df = st.session_state["cmp"]
        show = ["putaway", "dispatching", "routing", "on_time_rate", "lead_time_h_mean", "lead_time_h_p95",
                "walked_km_total", "putaway_wait_min_mean", "util_picker", "util_driver", "util_packer"]
        st.dataframe(df[[c for c in show if c in df]].round(3), width="stretch")
        df["variant"] = df.putaway + " / " + df.dispatching + " / " + df.routing
        st.plotly_chart(px.bar(df, x="variant", y="walked_km_total", title="Distance walked (km)"),
                        width="stretch")

with tab_cmp:
    st.divider()
    st.subheader("Find minimum staffing")
    tgt = st.slider("Target on-time rate", 0.80, 1.0, 0.98, 0.01)
    if st.button("Start staffing search"):
        from warehousesim.experiments.optimize import min_staffing
        prog2 = st.progress(0.0)
        tab, best = min_staffing(sc, pickers=(1, 2, 3, 4), drivers=(1, 2), packers=(1, 2), seeds=(sc.seed,), target_on_time=tgt,
                                 progress=lambda f: prog2.progress(f))
        if best is None:
            st.warning("No scenario in the search space reaches the target.")
        else:
            st.success(f"Smallest feasible crew per shift (pickers/drivers/packers): {best.staffing}")
        st.dataframe(tab[["staffing", "heads", "feasible", "on_time_rate", "lead_time_h_mean", "lead_time_h_p95", "util_picker"]].round(3), width="stretch")

with tab_real:
    st.caption("Import a folder of WMS CSV files, replay it in the model and validate against the observed results "
               "(format: docs/real-data.md). Example: examples/fake_real (an invented 'reality').")
    folder = st.text_input("Folder", "examples/fake_real")
    cal = st.checkbox("Calibrate handling times", True)
    rel = st.selectbox("Order release in the model", list(REGISTRY["release"]), index=list(REGISTRY["release"]).index("batch"),
                       key="real_rel")
    if st.button("Import & validate"):
        from warehousesim.analysis.validation import validate
        from warehousesim.data.calibration import calibrate_times
        from warehousesim.data.wms import import_wms, scenario_for
        wl, real, rep = import_wms(folder)
        st.text(str(rep))
        scr = scenario_for(wl, sc)
        scr.strategies.release = rel
        ev0, _ = run(scr, wl)
        v0 = validate(real, ev0)
        st.subheader("Model with default times")
        st.dataframe(v0.summary.round(3), width="stretch")
        if cal and real.tasks is not None:
            scr.times, _ = calibrate_times(scr, wl, real.tasks)
            ev1, _ = run(scr, wl)
            v1 = validate(real, ev1)
            st.subheader("After calibration")
            st.dataframe(v1.summary.round(3), width="stretch")
            v0 = v1
        d = v0.daily.melt("day", ["real_shipped", "sim_shipped"], var_name="Source", value_name="Orders")
        st.plotly_chart(px.line(d, x="day", y="Orders", color="Source", title="Orders shipped per day"), width="stretch")

with tab_insp:
    from warehousesim.ui import inspect as ins
    st.subheader("Order")
    shipped = ev[ev.event == "shipped"].order_id.dropna().unique()
    if len(shipped):
        oid = st.selectbox("Order", list(shipped[:2000]), index=min(10, len(shipped) - 1))
        l, r = st.columns([3, 2])
        l.dataframe(ins.order_events(ev, oid), width="stretch", hide_index=True)
        steps = ins.order_steps(ev, oid)
        r.plotly_chart(px.bar(steps, x="Hours", y="Stage", orientation="h", title="Where the time goes"), width="stretch")
    st.subheader("Worker day")
    wid = sorted(ev[ev.event == "worker_defined"].worker)
    c = st.columns(2)
    w_sel = c[0].selectbox("Worker", wid)
    d_sel = c[1].number_input("Day ", 0, days, min(1, days))
    fig = ins.worker_gantt(ev, w_sel, int(d_sel))
    if fig:
        st.plotly_chart(fig, width="stretch")
    else:
        st.info("No tasks on this day.")
    st.subheader("Bottlenecks")
    l, r = st.columns(2)
    l.plotly_chart(px.bar(ins.aisle_wait_by_aisle(ev, layout), title="Waiting time at aisle entry (h)"), width="stretch")
    r.plotly_chart(ins.pick_heatmap(ev, layout), width="stretch")

with tab_lay:
    import plotly.graph_objects as go
    nd = layout.nodes_df()
    sx, sy = [], []
    for a, b in layout.graph.edges:
        ia, ib = layout.index[a], layout.index[b]
        sx += [layout.xy[ia, 0], layout.xy[ib, 0], None]
        sy += [layout.xy[ia, 1], layout.xy[ib, 1], None]
    fig = go.Figure([go.Scatter(x=sx, y=sy, mode="lines", line=dict(color="#bbb", width=1), hoverinfo="skip"),
                     go.Scatter(x=nd.x, y=nd.y, mode="markers+text", text=[n if z not in ("storage", "walking", "crossaisle") else "" for n, z in zip(nd.name, nd.zone)],
                                textposition="top center", marker=dict(size=6, color=["#257de0" if z == "storage" else "#9aa0a6" if z in ("walking", "crossaisle") else "#e8710a" for z in nd.zone]),
                                hovertext=nd.name)])
    fig.update_layout(height=560, showlegend=False, yaxis=dict(autorange="reversed", scaleanchor="x"), margin=dict(l=0, r=0, t=10, b=0))
    c = st.columns(4)
    c[0].metric("Storage slots", f"{layout.n_slots:,}")
    c[1].metric("Volume", f"{layout.slot_vol.sum()/1000:,.0f} m³")
    c[2].metric("Distance inbound → packing", f"{layout.dist(layout.IN, layout.PACK):.0f} m")
    c[3].metric("Mean distance packing → slot", f"{layout.D[layout.PACK, layout.slot_node].mean():.0f} m")
    st.plotly_chart(fig, width="stretch")
    st.caption("Change aisles/positions in the Parameters tab (Layout section); the simulation then runs on this layout.")

with tab_exp:
    from warehousesim.experiments.plan import (build_runs, execute, read_plan, results_xlsx, summarize_runs,
                                               template_files)
    st.caption("Upload an experiment plan (Excel, CSV or TXT): one row = one run, one column = one parameter "
               "(e.g. strategies.putaway, staffing, layout.aisles). All runs are executed one after another. "
               "Columns: run, replications, seeds, base, staffing and any parameter path from baseline.yaml.")
    csv_t, xlsx_t = template_files()
    c = st.columns(2)
    c[0].download_button("Template (CSV)", csv_t, "experiment_plan.csv")
    c[1].download_button("Template (Excel, with help)", xlsx_t, "experiment_plan.xlsx")
    use_params = st.checkbox("Use the settings from the Parameters tab as base (otherwise the file defaults)", True)
    up = st.file_uploader("Experiment plan", type=["csv", "txt", "xlsx"])
    if up is not None:
        try:
            plan = read_plan(up, up.name)
            runs, errs = build_runs(plan, sc if use_params else base)
        except Exception as e:
            plan, runs, errs = None, [], [f"File cannot be read: {e}"]
        if plan is not None:
            st.dataframe(plan, width="stretch")
        if errs:
            st.error("Invalid plan:\n\n" + "\n".join(f"- {x}" for x in errs))
        elif runs:
            n_sim = sum(len(r.seeds) for r in runs)
            st.info(f"{len(runs)} runs, {n_sim} simulations.")
            if st.button("Start experiments"):
                bar = st.progress(0.0, "starting …")
                df_ = execute(runs, progress=lambda f, m: bar.progress(min(f, 1.0), m))
                summ_ = summarize_runs(df_, runs)
                st.session_state["exp"] = dict(plan=plan, df=df_, summ=summ_)
    exp = st.session_state.get("exp")
    if exp:
        st.subheader("Results")
        st.dataframe(exp["summ"].round(3), width="stretch")
        metrics = [m for m in ["on_time_rate", "lead_time_h_mean", "lead_time_h_p95", "walked_km_total",
                               "walked_km_picker", "walked_km_driver", "putaway_wait_min_mean",
                               "aisle_wait_h_total", "util_picker", "util_driver", "util_packer"] if m in exp["summ"]]
        m = st.selectbox("Metric", metrics, key="exp_metric")
        err = exp["summ"][m + "_ci"] if m + "_ci" in exp["summ"] and exp["summ"][m + "_ci"].notna().any() else None
        st.plotly_chart(px.bar(exp["summ"], x="run", y=m, error_y=err, title=m + (" (mean ± 95 % CI)" if err is not None else "")),
                        width="stretch")
        with st.expander("Individual runs"):
            st.dataframe(exp["df"].round(3), width="stretch")
        c = st.columns(2)
        c[0].download_button("Results (Excel)", results_xlsx(exp["plan"], exp["summ"], exp["df"]), "results.xlsx")
        c[1].download_button("Summary (CSV)", exp["summ"].to_csv(index=False), "summary.csv")
