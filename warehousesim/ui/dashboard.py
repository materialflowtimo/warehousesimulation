"""Streamlit dashboard:  streamlit run warehousesim/ui/dashboard.py"""
from __future__ import annotations

import itertools
import json
from pathlib import Path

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
from warehousesim.scenarios import HandlingStep, Scenario, Truck, TruckLine
from warehousesim.strategies import REGISTRY
from warehousesim.ui.sections import SECTIONS, ref

st.set_page_config(page_title="Warehouse Simulation", layout="wide")
st.title("Warehouse Simulation")


_PLAN_DIR = Path(__file__).resolve().parents[2] / "assets"


def _plan_stamp() -> int:
    """Modification time of the saved position file. Part of the cache keys below, so that every change made in the
    calibration tool invalidates the cached layout and simulation results."""
    total = 0
    for name in ("shelf_locations.json", "article_table.csv", "initial_stock.csv"):        # calibration + hand-edited article settings
        f = _PLAN_DIR / name
        total += f.stat().st_mtime_ns if f.exists() else 0
    return total


def _save_positions(mapping: dict) -> None:
    """Write calibration edits to the draft AND to the file the simulation reads (shelf_locations.json)."""
    serialized = json.dumps(mapping, indent=2)
    (_PLAN_DIR / "shelf_locations.draft.json").write_text(serialized, encoding="utf-8")
    (_PLAN_DIR / "shelf_locations.json").write_text(serialized, encoding="utf-8")


def _user_queue_running() -> bool:
    """A queue the user started is running (the automatic baseline preview does not count)."""
    q = st.session_state.get("live_queue")
    return bool(q is not None and not q.finished and not st.session_state.get("queue_is_baseline"))


SCOPE_LABEL = {"line": "every line", "first": "first line only", "last": "last line only"}
UNLOAD_SCOPE = {"line": "every pallet", "first": "once per truck, at the start", "last": "once per truck, at the end"}


def _phase_table(key, steps, per_a, per_b, *, scope=None, scope_help="", walk_places=None):
    """Editable list of phases (one place for all phase tables: picking, packing, unloading, depalletizing).
    per_a / per_b: column titles of the two time columns (seconds per ... / seconds per ...);
    scope: {HandlingStep.scope: label} adds the 'done' column; walk_places: node names adds 'walk to first'.
    Returns (list of HandlingStep, edited table)."""
    cols = ["name", "seconds", "per_unit"] + (["scope"] if scope else []) + (["walk_to"] if walk_places else [])
    df = pd.DataFrame([x.model_dump() for x in steps], columns=cols).astype(
        {"name": str, "seconds": float, "per_unit": float, **({"walk_to": str} if walk_places else {})})
    if scope:
        df["scope"] = df["scope"].map(scope)
    df = df.rename(columns={"name": "phase", "seconds": per_a, "per_unit": per_b, "scope": "done", "walk_to": "walk to first"})
    cfg = {"phase": st.column_config.TextColumn("phase", required=True),
           per_a: st.column_config.NumberColumn(min_value=0.0, step=1.0, format="%.1f"),
           per_b: st.column_config.NumberColumn(min_value=0.0, step=0.5, format="%.1f")}
    if scope:
        cfg["done"] = st.column_config.SelectboxColumn("done", options=list(scope.values()), help=scope_help or None)
    if walk_places:
        cfg["walk to first"] = st.column_config.SelectboxColumn(
            "walk to first", options=walk_places, help="Node the worker walks to before this phase (empty = stays).")
    ed = st.data_editor(df, num_rows="dynamic", hide_index=True, width="stretch", key=key, column_config=cfg)
    fill = {per_a: 0.0, per_b: 0.0, **({"done": scope["line"]} if scope else {}), **({"walk to first": ""} if walk_places else {})}
    ed = ed.dropna(subset=["phase"]).fillna(fill)
    back = {v: k_ for k_, v in scope.items()} if scope else {}
    out = [HandlingStep(name=str(r["phase"]), seconds=float(r[per_a]), per_unit=float(r[per_b]),
                        **({"scope": back[r["done"]]} if scope else {}),
                        **({"walk_to": str(r["walk to first"] or "")} if walk_places else {})) for _, r in ed.iterrows()]
    return out, ed


@st.cache_resource
def _layout(cfg_json: str, plan_stamp: int = 0) -> Layout:
    return Layout(Scenario.model_validate_json(cfg_json).layout)


@st.cache_data(show_spinner="Generating synthetic data …")
def _workload(cfg_json: str):
    sc = Scenario.model_validate_json(cfg_json)
    return generate(sc.workload, sc.seed)


@st.cache_data(show_spinner="Running simulation …")
def _run(cfg_json: str, plan_stamp: int = 0):
    sc = Scenario.model_validate_json(cfg_json)
    wl = _workload(Scenario(workload=sc.workload, seed=sc.seed).model_dump_json())
    ev, wh = run(sc, wl, _layout(cfg_json, plan_stamp))
    return ev, wh.t_end


@st.cache_data(show_spinner="Loading the saved run …", max_entries=2)
def _load_saved(run_id: str):
    from warehousesim import runs as run_store
    r = run_store.load_run(run_id)
    return r.meta, r.scenario.model_dump_json(), r.events, kpis(r.events, r.meta["t_end"])


@st.cache_data(show_spinner=False, max_entries=4)
def _idle_page(cfg_json: str, plan_stamp: int = 0) -> str:
    """The 2D view without a run: only the layout."""
    from warehousesim.ui import player
    sc_ = Scenario.model_validate_json(cfg_json)
    return player.page({"static": player.PlayerBuilder(_layout(cfg_json, plan_stamp)).static(sc_.workload.days * DAY),
                        "chunk": None})


@st.cache_data(show_spinner=False, max_entries=500)
def _run_kpis(cfg_json: str, plan_stamp: int = 0) -> dict:
    """KPIs only (no event log kept): comparison runs would otherwise keep ~70 MB of events per run in memory."""
    sc = Scenario.model_validate_json(cfg_json)
    sc.log_steps = False
    wl = _workload(Scenario(workload=sc.workload, seed=sc.seed).model_dump_json())
    ev, wh = run(sc, wl, _layout(cfg_json, plan_stamp))
    return kpis(ev, wh.t_end)


def _name_of(spec) -> str:
    return spec if isinstance(spec, str) else spec["name"]


tab_run, tab_master, tab_sim = st.tabs(["Simulation run", "Master data", "Simulation"])
m_art, m_lay, m_real = tab_master.tabs(["Articles", "Layout and positions", "WMS import"])
tab_kpi, tab_anim = tab_sim.tabs(["KPIs", "2D view"])
kpi_head = tab_kpi.container()          # choice of the saved runs to analyse (filled below)
k_over, k_ord, k_wrk, k_bot, k_cmp = tab_kpi.tabs(["Overview", "Order", "Worker day", "Bottlenecks", "Compare runs"])

with tab_run:
    files = list_scenarios()
    name = "plan_pallets"          # the real building + pallet rack + trucks (scenarios/plan.yaml = the same without rack)
    st.caption("Simulated warehouse: the real building with pallet rack, forklift and truck goods receipt. All values below "
               "start from scenarios/plan_pallets.yaml (scenarios/plan.yaml = the same warehouse without rack and trucks); the result is what you add to the queue in 'Simulation' → '2D view'. "
               f"'{ref('advanced')}' shows the complete configuration and can save it as a new settings file.")
    base = Scenario.from_yaml(SCENARIO_DIR / f"{name}.yaml")
    sc = base.model_copy(deep=True)
    if (_PLAN_DIR / "article_table.csv").exists():                      # hand-edited article settings (editor below)
        sc.article_table = str(_PLAN_DIR / "article_table.csv")
    k = lambda x: f"{x}@{name}"  # noqa: E731  widget keys per file -> switching file resets the controls
    summary_slot = st.container()                                       # "what is switched on" - filled below once everything is set

    with st.expander(SECTIONS["workload"], expanded=True):
        sc.workload.days = st.slider("Days", 1, max(60, base.workload.days), base.workload.days, key=k("days"))
        sc.workload.orders = st.slider("Orders (total)", 100, max(20_000, base.workload.orders), base.workload.orders,
                                       step=100, key=k("orders"))
        sc.workload.skus = st.slider("Articles (SKUs)", 100, max(6000, base.workload.skus), base.workload.skus,
                                     step=100, key=k("skus"))
        c1, c2, c3 = st.columns(3)
        sc.workload.urgent_share = c1.slider("Urgent orders (deadline today)", 0.0, 1.0, float(base.workload.urgent_share), 0.05,
                                             key=k("urgent"), help="Due today at the cut-off, at the latest 2 h after arrival.")
        sc.workload.relaxed_share = c2.slider("Relaxed orders (later deadline)", 0.0, max(0.0, 1.0 - sc.workload.urgent_share),
                                              min(float(base.workload.relaxed_share), 1.0 - sc.workload.urgent_share), 0.05,
                                              key=k("relaxed"), help="The rest of the customer orders keeps the normal deadline "
                                              "(next cut-off). Production orders have their own lead time.")
        sc.workload.relaxed_days = c3.number_input("Relaxed: days later", 1, 10, int(base.workload.relaxed_days), key=k("relaxed_days"),
                                                   help="2 = the day after tomorrow")
        sc.workload.unpack_share = st.slider("Articles taken out of the carton (label on)", 0.0, 1.0,
                                             float(base.workload.unpack_share), 0.05, key=k("unpack"))
        sc.workload.repack_share = st.slider("Articles repacked and relabelled (e.g. screws)", 0.0,
                                             max(0.0, 1.0 - sc.workload.unpack_share),
                                             min(float(base.workload.repack_share), 1.0 - sc.workload.unpack_share),
                                             0.05, key=k("repack"))
        sc.workload.fixed_share = st.slider("Articles with a fixed storage place (rest: chaotic)", 0.0, 1.0,
                                            float(base.workload.fixed_share), 0.05, key=k("fixed"),
                                            help="Fixed articles always go to their ONE place (set per article via "
                                                 "fixed_location in the article table, otherwise a place near packing, "
                                                 "fast movers first). The 'Putaway' strategy rules all other articles.")
        sc.fixed_full = st.selectbox("Fixed place is full", ["chaotic", "block"],
                                     index=["chaotic", "block"].index(base.fixed_full), key=k("fixedfull"),
                                     help="chaotic = use another free place; block = putaway is blocked")
        sc.seed = int(st.number_input("Seed", 1, 99999, base.seed, key=k("seed")))

    with st.expander(SECTIONS["staff"], expanded=True):
        st.markdown("**Staff per shift**")
        st.caption("Every number counts per shift. There is an early crew (6–14 h) and a late crew (14–22 h) of the same size, "
                   "so 2 per shift are 4 people in total (the 'Follow' list in the 2D view shows all of them with their shift).")
        p0, d0, k0, r0 = crew_from(base)
        num = lambda label, val, key, lo=1, hi=200: int(st.number_input(label, lo, hi, int(val), 1, key=k(key)))   # noqa: E731
        if base.walker_only:
            st.caption("Walkers only: inbound walkers carry goods from IN to a shelf and store them (receivers), outbound "
                       "walkers walk around, pick and pack (pickers). No forklifts.")
            pickers = num("Outbound walkers = pickers (per shift)", max(1, p0), "pickers")
            receivers = num("Inbound walkers = store to shelf (per shift)", max(1, r0), "receivers")
            if (pickers, receivers) != (max(1, p0), max(1, r0)):                       # only if changed
                sc = sc.with_walker_staffing(pickers, receivers)
            st.markdown("**Resources**")
            sc.trolleys = pickers                                                      # every picker gets a trolley
            st.caption(f"Trolleys: {sc.trolleys} (one per picker of a shift, set automatically). A pick tour goes with a "
                       "trolley if it contains a heavy article (and for production orders), otherwise with a bin. The "
                       "capacity of the carrier limits how many orders are batched.")
            sc.aisle_capacity = num("People per aisle (0 = unlimited)", base.aisle_capacity, "aislecap", 0, 20)
            sc.pack_stations = num("Pack stations", base.pack_stations, "stations", 1, 50)
            sc.heavy_kg = float(st.number_input("Heavy article from … kg per unit", 0.5, 100.0, float(base.heavy_kg), key=k("heavykg")))
            c1, c2 = st.columns(2)
            sc.bin_volume_l = float(c1.number_input("Bin litres", 1.0, 2000.0, float(base.bin_volume_l), key=k("binl")))
            sc.bin_kg = float(c2.number_input("Bin kg", 1.0, 1000.0, float(base.bin_kg), key=k("binkg")))
            sc.trolley_volume_l = float(c1.number_input("Trolley litres", 1.0, 5000.0, float(base.trolley_volume_l), key=k("trl")))
            sc.trolley_kg = float(c2.number_input("Trolley kg", 1.0, 2000.0, float(base.trolley_kg), key=k("trkg")))
        else:
            pickers = num("Pickers", max(1, p0), "pickers")
            drivers = num("Forklift drivers", max(1, d0), "drivers")
            packers = num("Packers", max(1, k0), "packers")
            receivers = num("Receiving (depalletizing / shelf)", max(1, r0), "receivers")
            if (pickers, drivers, packers, receivers) != (max(1, p0), max(1, d0), max(1, k0), max(1, r0)):  # only if changed
                sc = sc.with_staffing(pickers, drivers, packers, receivers)
            st.markdown("**Resources**")
            sc.forklifts = num("Forklifts (vehicles)", base.forklifts, "forklifts")
            sc.aisle_capacity = num("People per aisle (0 = unlimited)", base.aisle_capacity, "aislecap", 0, 20)
            sc.pack_stations = num("Pack stations", base.pack_stations, "stations", 1, 50)

    with st.expander(SECTIONS["strategies"], expanded=True):
        st.caption("Choose one option per line for one run, or several to compare them: every selected option is combined "
                   "with every other one (one run per combination). 'Add to the queue' at the bottom of this tab collects them.")
        from warehousesim.integrations.ware_ops import library_available
        from warehousesim.strategies.release import PickList
        from warehousesim.strategies.ware_ops import ALGORITHMS as WARE_OPS_ROUTING
        from warehousesim.strategies.ware_ops_dispatching import RULES as WARE_OPS_RULES
        lib = library_available()                                 # ware_ops_algos (Python 3.13 env)
        wkey = {"routing": "algorithm", "dispatching": "rule"}
        flow_slot = st.container()                                # the flowchart is filled in below once all settings are known

        def _spec(cat, label):
            return {"name": "ware_ops", wkey[cat]: label.split(":", 1)[1]} if label.startswith("ware_ops:") else label

        def _choose(cat, label):
            """Multiselect of one strategy category -> list of (label, spec)."""
            cur = getattr(base.strategies, cat)
            cur_label = _name_of(cur)
            opts = [n for n in REGISTRY[cat] if n not in ("replay", "external", "ware_ops") or _name_of(cur) == n]
            if cat in wkey and lib:
                opts += [f"ware_ops:{a_}" for a_ in (WARE_OPS_ROUTING if cat == "routing" else WARE_OPS_RULES)]
                if isinstance(cur, dict) and _name_of(cur) == "ware_ops":
                    cur_label = f"ware_ops:{cur.get(wkey[cat], 's_shape' if cat == 'routing' else 'fifo')}"
            opts = [o for o in dict.fromkeys(opts) if o != "ware_ops" or cur_label == "ware_ops"]
            got = st.multiselect(label, opts, [cur_label] if cur_label in opts else opts[:1], key=k(cat + "_m"))
            if not got:
                st.warning(f"{label}: nothing selected – using {opts[0]}.")
                got = opts[:1]
            return [(g, cur if g == cur_label else _spec(cat, g)) for g in got]       # keep file parameters for the file's choice

        st.markdown("#### ① Goods receipt and storage")
        ch = {}
        for cat, label, hint in [
                ("storage", f"Inbound: Shelf or pallet rack (only with pallet rows, see {ref('layout')})",
                 "Decides per delivered pallet: depalletize to the Shelf, or keep it on the pallet in the rack."),
                ("putaway", "Putaway (chaotic articles)", "Which shelf place a depalletized article is stored at."),
                ("replenishment", "Replenishment (rack → shelf, or reserve → forward)",
                 "When and how much is moved from the rack to the Shelf (inbound people, forklift).")]:
            st.caption(hint)
            ch[cat] = _choose(cat, label)
        st.markdown("#### ② Orders: batching and scheduling")
        # ---- order release
        cur_rel0 = base.strategies.release
        rel_opts = [n for n in REGISTRY["release"] if n not in ("replay", "external", "ware_ops") or _name_of(cur_rel0) == n]
        rel_name = st.selectbox("Order release", rel_opts, index=rel_opts.index(_name_of(cur_rel0)) if _name_of(cur_rel0) in rel_opts else 0,
                                key=k("release"))
        rel_options = [(None, cur_rel0 if rel_name == _name_of(cur_rel0) else rel_name)]
        if rel_name == "pick_list" and str(cur_rel0.get("batch_method", "") if isinstance(cur_rel0, dict) else "").startswith("external:"):
            st.info(f"Pick list uses the external batching function {cur_rel0['batch_method'][9:]} (set in the scenario file / Advanced YAML).")
        elif rel_name == "pick_list":
            cur_rel = cur_rel0 if isinstance(cur_rel0, dict) and _name_of(cur_rel0) == "pick_list" else {}
            st.caption("Pick list: sort, batch and schedule the waiting orders. Batch size 1 + list order 'fcfs' = first come, "
                       "first served. Which task a walker takes next: see 'Dispatching'.")
            size_opts = sorted({1, 2, 3, 4, 5, 6, 8, 10, 12, 16, 20, int(cur_rel.get("batch_size", 1))})
            sizes = st.multiselect("Batch sizes (orders per pick tour)", size_opts, [int(cur_rel.get("batch_size", 1))], key=k("pl_sizes")) or [1]
            cur_params = dict(cur_rel.get("batch_params") or {})
            cur_method = cur_rel.get("batch_method", "fcfs")
            if cur_method == "ware_ops":
                cur_method = f"ware_ops:{cur_params.get('algorithm', 'seed')}"
            methods = list(PickList.METHODS) + ([f"ware_ops:{a_}" for a_ in ("fifo", "due_date", "random", "seed", "clark_wright")] if lib else [])
            if cur_method not in methods:
                methods.append(cur_method)
            msel = st.multiselect("Batching methods", methods, [cur_method], key=k("pl_methods")) or [cur_method]
            mparams = {m_: {} for m_ in msel}
            if "shared_location" in msel:
                lv = list(PickList.LEVELS)
                mparams["shared_location"]["level"] = st.selectbox(
                    "shared_location: orders have in common …", lv, key=k("pl_level"), index=lv.index(cur_params.get("level", "node")),
                    format_func=lambda x: {"sku": "the same article", "slot": "the same shelf place (compartment)",
                                           "node": "the same shelf / location", "aisle": "the same aisle"}[x])
            if "ware_ops:seed" in msel:
                seeds = ["most_positions", "fewest_positions", "closest_to_depot", "random"]
                sims = ["shared_articles", "min_distance"]
                mparams["ware_ops:seed"] = {"algorithm": "seed",
                    "seed": st.selectbox("ware_ops seed: seed order", seeds, key=k("pl_seed"), index=seeds.index(cur_params.get("seed", seeds[0]))),
                    "similarity": st.selectbox("ware_ops seed: similarity to the seed", sims, key=k("pl_sim"),
                                               index=sims.index(cur_params.get("similarity", sims[0])))}
            if "ware_ops:clark_wright" in msel:
                rts = list(WARE_OPS_ROUTING)
                mparams["ware_ops:clark_wright"] = {"algorithm": "clark_wright",
                    "routing": st.selectbox("ware_ops clark_wright: routing used to rate merges", rts, key=k("pl_rt"),
                                            index=rts.index(cur_params.get("routing", "s_shape")))}
            for m_ in msel:
                if m_.startswith("ware_ops:") and not mparams[m_]:
                    mparams[m_] = {"algorithm": m_.split(":", 1)[1]}
            order_by = st.selectbox("List order", PickList.SORTS, index=PickList.SORTS.index(cur_rel.get("sort", "fcfs")), key=k("pl_sort"))
            max_wait = float(st.number_input("Release an incomplete batch after … min (0 = never)", 0.0, 480.0,
                                             float(cur_rel.get("max_wait_min", 30.0)), 5.0, key=k("pl_wait")))
            times_txt = st.text_input("Release times of day in hours, e.g. 8, 11, 14 (empty = continuous)",
                                      ", ".join(f"{h:g}" for h in cur_rel.get("release_times", [])), key=k("pl_times"))
            try:
                rel_times = [float(x) for x in times_txt.replace(";", ",").split(",") if x.strip()]
                if any(not 0 <= h < 24 for h in rel_times):
                    raise ValueError
            except ValueError:
                st.error("Release times must be numbers between 0 and 24 – ignored.")
                rel_times = list(cur_rel.get("release_times", []))
            cart = float(st.number_input("Max volume per batch in litres (0 = no limit)", 0.0, 20000.0,
                                         float(cur_rel.get("cart_volume", 0.0)), 50.0, key=k("pl_cart")))
            rel_options = []
            for m_ in msel:
                for z_ in sizes:
                    prm = mparams[m_]
                    rel_options.append((f"{m_} size {z_}", {
                        "name": "pick_list", "batch_size": z_, "batch_method": "ware_ops" if m_.startswith("ware_ops:") else m_,
                        "sort": order_by, "max_wait_min": max_wait, "release_times": rel_times, "cart_volume": cart,
                        **({"batch_params": prm} if prm else {})}))
        elif rel_name == "wave":
            iv = cur_rel0.get("interval_min", 60) if isinstance(cur_rel0, dict) else 60
            rel_options = [(None, {"name": "wave", "interval_min": st.slider("Wave interval (min)", 10, 240, int(iv), key=k("wave"))})]
        st.markdown("#### ③ Execution: tasks and picking")
        for cat, label, hint in [
                ("dispatching", "Dispatching", "Which open task a free worker takes next (applies to unloading, putaway, replenishment, picking)."),
                ("routing", "Pick routing", "In which order a pick tour visits its stops.")]:
            st.caption(hint)
            ch[cat] = _choose(cat, label)
        # the first choice of every line is what the settings (and the YAML view) show; the others are variants
        sc.strategies.putaway, sc.strategies.dispatching = ch["putaway"][0][1], ch["dispatching"][0][1]
        sc.strategies.routing, sc.strategies.replenishment = ch["routing"][0][1], ch["replenishment"][0][1]
        sc.strategies.release = rel_options[0][1]
        sc.strategies.storage = ch["storage"][0][1]
        variants = list(itertools.product(ch["putaway"], ch["dispatching"], ch["routing"], ch["replenishment"], rel_options,
                                          ch["storage"]))
        st.metric("Variants", len(variants), help="Number of combinations of the selected options.")

    with st.expander(SECTIONS["goods"]):
        ib0, ib = base.inbound, sc.inbound
        ib.trucks = st.checkbox("Goods arrive by truck (unloaded with the forklift at the gate)", ib0.trucks, key=k("trucks"),
                                help="Off: deliveries simply appear at IN. On: a truck docks at a gate, a receiver fetches the forklift and "
                                     "unloads it pallet by pallet into the inbound area (IN). Every pallet is then depalletized "
                                     "(-> Shelf) or driven into the pallet rack, as the 'Inbound' strategy says.")
        if ib.trucks:
            tc = st.columns(3)
            sc.docks = int(tc[0].number_input("Gates (trucks unloading at the same time)", 1, 10, min(10, max(1, int(base.docks))),
                                              1, key=k("gates")))
            ib.buffer_pallets = int(tc[1].number_input("Pallets that fit into the inbound area", 1, 500, int(ib0.buffer_pallets), 1,
                                                       key=k("inbuf"), help="A truck waits (stays at the gate) while the inbound area is "
                                                                            "full; a place is free again when the pallet is stored or depalletized."))
            sources = {"deliveries": "From the generated deliveries (dummy)", "list": "Truck list (table below)", "file": "CSV file"}
            pick_src = tc[2].selectbox("Truck plan from", list(sources.values()), index=list(sources).index(ib0.source), key=k("trsrc"))
            ib.source = next(kk for kk, vv in sources.items() if vv == pick_src)
            if ib.source == "deliveries":
                c2 = st.columns(2)
                ib.trucks_per_day = int(c2[0].number_input("Trucks per delivery day", 1, 20, int(ib0.trucks_per_day), 1, key=k("trpd")))
                hrs = c2[1].text_input("Arrival hours (comma separated)", ", ".join(f"{h:g}" for h in ib0.hours), key=k("trhours"))
                try:
                    ib.hours = [float(x) for x in hrs.replace(";", ",").split(",") if x.strip()] or [8.0]
                except ValueError:
                    st.warning("Arrival hours: numbers separated by commas, e.g. 7, 10, 13")
                st.caption("Every delivery row (= one pallet) of a day is put on one of these trucks in turn.")
            elif ib.source == "list":
                st.caption("One row = one article on a truck. pallets = number of pallets of this article; units per pallet 0 = "
                           "a full pallet. Dummy numbers - replace them with the real truck list (or use the CSV file option).")
                rows = [dict(truck_id=t.id, day=t.day, hour=t.hour, sku=l.sku, pallets=l.pallets, units_per_pallet=l.units_per_pallet)
                        for t in ib0.truck_list for l in t.lines]
                if not rows:
                    dummy = Path("scenarios/trucks_dummy.csv")
                    rows = pd.read_csv(dummy).head(18).to_dict("records") if dummy.exists() else []
                cur = pd.DataFrame(rows, columns=["truck_id", "day", "hour", "sku", "pallets", "units_per_pallet"])
                te = st.data_editor(cur, num_rows="dynamic", hide_index=True, width="stretch", key=k("trucklist"), column_config={
                    "day": st.column_config.NumberColumn(min_value=0, step=1), "hour": st.column_config.NumberColumn(min_value=0.0, max_value=24.0, step=0.5),
                    "pallets": st.column_config.NumberColumn(min_value=1, step=1), "units_per_pallet": st.column_config.NumberColumn(min_value=0, step=1)})
                te = te.dropna(subset=["truck_id", "sku"])
                byt: dict[str, Truck] = {}
                for _, r in te.iterrows():
                    t_ = byt.setdefault(str(r["truck_id"]), Truck(id=str(r["truck_id"]), day=int(r["day"] or 0), hour=float(r["hour"] or 8.0)))
                    t_.lines.append(TruckLine(sku=str(r["sku"]), pallets=int(r["pallets"] or 1), units_per_pallet=int(r["units_per_pallet"] or 0)))
                ib.truck_list = list(byt.values())
                st.caption(f"{len(ib.truck_list)} truck(s), {int(te['pallets'].fillna(1).sum())} pallets. Article numbers as in the Master data tab (SKU00000 ...).")
            else:
                ib.truck_file = st.text_input("CSV file (truck_id, day, hour, sku, pallets, units_per_pallet)", ib0.truck_file or "scenarios/trucks_dummy.csv",
                                              key=k("trfile"))
            st.markdown("**Unloading a truck (phases)**")
            st.caption("Per pallet; 'first' / 'last' phases are done once per truck. The forklift is fetched from FK and brought back.")
            sc.times.unload_steps, _ = _phase_table(k("unload_steps"), base.times.unload_steps, "s per pallet", "s per unit", scope=UNLOAD_SCOPE,
                                                    scope_help="Once per truck: opening the truck / handing over the papers.")
        st.markdown("**Depalletizing (phases)**")
        st.caption("A pallet that goes to the Shelf is opened first: these phases per pallet (and per unit on it). The cartons are then "
                   "carried to the shelf places in chunks.")
        sc.times.depal_steps, de = _phase_table(k("depal_steps"), base.times.depal_steps, "s per pallet", "s per unit")
        dm = st.columns(2)
        dm[0].metric("Depalletizing per pallet", f"{de['s per pallet'].sum():.0f} s")
        dm[1].metric("... plus per unit", f"{de['s per unit'].sum():.0f} s")

    with st.expander(SECTIONS["picking"]):
        sc.log_steps = st.checkbox("Log every pick/handling step (hover text in the 2D view)", base.log_steps, key=k("logsteps"),
                                   help="Off: about 30 % fewer events in the saved run, same results (no phase text when hovering).")
        sc.merge_stops = st.checkbox("One stop per shelf place: lines of a tour at the same place are done together", base.merge_stops,
                                     key=k("merge"),
                                     help="Walking there happens once anyway. With this switch on, phases marked 'first line only' "
                                          "(e.g. find the compartment, open the carton / bag) and 'last line only' (e.g. close "
                                          "the carton) are done once per stop; counting, packing etc. still per line. "
                                          "Combine with the batching method 'shared_location' to get such stops.")

        tm = sc.times
        st.caption("What a worker does at the shelf is a list of phases with seconds per order line and per unit; "
                   "the 2D view shows the current phase and the seconds left when you hover over the worker. "
                   "Every article type (direct / unpack / repack, set in Master data → Articles) can have its own "
                   "pick phases and handling phases. Times are estimates until calibrated with real data.")

        def phases(label, key, steps):
            """Editable list of phases; returns (list of HandlingStep, seconds per line, seconds per unit)."""
            lst, ed = _phase_table(k(key), steps, "s per line", "s per unit", scope=SCOPE_LABEL, scope_help="Only matters with 'One stop per shelf place'.")
            return lst, float(ed["s per line"].sum()), float(ed["s per unit"].sum())

        st.markdown("**Picking – general phases** (used by every article type without its own pick phases); the pick time is the sum of the phases")
        tm.pick_steps, tm.pick_base, tm.pick_per_unit = phases("pick", "pick_steps", base.times.pick_steps)
        pc = st.columns(2)
        pc[0].metric("Pick time per line (sum)", f"{tm.pick_base:.0f} s")
        pc[1].metric("Pick time per unit (sum)", f"{tm.pick_per_unit:.0f} s")

        dists = ["lognormal", "normal"]
        for kind, lab in (("direct", "Direct articles (taken as they are)"),
                          ("unpack", "Unpack articles (out of the carton, label on)"),
                          ("repack", "Repack articles (new packaging, relabel)")):
            st.markdown(f"**{lab}**")
            own_default = getattr(base.times, f"{kind}_pick_steps")
            own = st.checkbox("Own pick phases for this type", own_default is not None, key=k(f"{kind}_ownpick"))
            if own:
                lst, _, _ = phases("pick", f"{kind}_pick", own_default if own_default is not None else base.times.pick_steps)
                setattr(tm, f"{kind}_pick_steps", lst)
            else:
                setattr(tm, f"{kind}_pick_steps", None)
            st.markdown("Handling phases after the pick" + (" (none = the article is just taken)" if kind == "direct" else ""))
            lst, per_line, per_unit = phases(kind, f"{kind}_steps", getattr(base.times, f"{kind}_steps"))
            setattr(tm, f"{kind}_steps", lst)
            setattr(tm, f"{kind}_base", per_line)
            setattr(tm, f"{kind}_per_unit", per_unit)
            if lst:
                hc = st.columns(4)
                hc[0].metric("Per line", f"{per_line:.0f} s")
                hc[1].metric("Per unit", f"{per_unit:.0f} s")
                setattr(tm, f"{kind}_noise", hc[2].number_input("spread (sd / mean)", 0.0, 1.0, float(getattr(base.times, f"{kind}_noise")), 0.05, key=k(f"{kind}_n")))
                setattr(tm, f"{kind}_dist", hc[3].selectbox("distribution", dists, index=dists.index(getattr(base.times, f"{kind}_dist")), key=k(f"{kind}_d"),
                                                            help="lognormal: never negative, rare long outliers. normal: symmetric, cut off at 10 % of the mean."))

    with st.expander(SECTIONS["packing"]):
        sc.pack_by_steps = st.checkbox("Pack in phases (the list below)", base.pack_by_steps, key=k("packsteps"),
                                       help="Walkers only: the picker packs the order himself after dropping the pick, at a pack "
                                            "station (wait if all are busy). Otherwise: the pack task takes the sum of the "
                                            "phases instead of 'pack_base + pack_per_line'. Off: walker-only orders are "
                                            "handed over without a packing step.")
        st.caption("Phases one after the other; every phase has its time per order and per order line, and optionally a "
                   "place the worker walks to first. The walk is shown in the 2D view, the phase when you hover over the worker.")
        places = ["", "PACK", "OUT", "RET", "IN", "GB", "PROD"]
        sc.times.pack_steps, ped = _phase_table(k("pack_steps"), base.times.pack_steps, "s per order", "s per order line", walk_places=places)
        pm = st.columns(3)
        pm[0].metric("Per order", f"{ped['s per order'].sum():.0f} s")
        pm[1].metric("Per order line", f"{ped['s per order line'].sum():.0f} s")
        pm[2].metric("Typical order (2 lines)", f"{ped['s per order'].sum() + 2 * ped['s per order line'].sum():.0f} s")

    d0_ = base.disruptions
    with st.expander(SECTIONS["layout"]):
        if sc.layout.building_plan:
            st.caption("Building floor plan as background (12 shelf columns × 22 positions). Aisles and positions are "
                       "fixed by the plan; edit node positions and the walking graph in the '2D view' tab.")
            st.markdown("**Pallet rack (rows 13 to 20)**")
            st.caption("Up to 8 rows of real pallet racks (Euro pallets, no compartments) to the LEFT of the shelf columns, with "
                       "a walking aisle per two rows (W7: A13 right, A14 left; W8: A15/A16; W9: A17/A18; W10: A19/A20) and the forklift station FK at the top. "
                       "Deliveries go to the Shelf or onto the rack as a pallet - set the rule in '" + ref("strategies") + "' (Inbound). "
                       "Pickers may take single cartons from the rack; inbound walkers bring pallets with the forklift and "
                       "replenish the Shelf from the rack (Replenishment strategy). Needs 'walker only' (plan).")
            pc = st.columns(3)
            sc.layout.pallet_rows = int(pc[0].selectbox("Pallet rows", list(range(9)), index=int(base.layout.pallet_rows), key=k("pallet_rows"),
                                                        help="0 = no pallet rack. Two rows share one aisle: 2 = rows 13+14, 8 = rows 13-20 (4 aisles)."))
            if sc.layout.pallet_rows:
                sc.layout.pallet_positions = int(pc[1].number_input("Bays per row", 2, 60, int(base.layout.pallet_positions), 1, key=k("pallet_pos")))
                sc.layout.pallet_levels = int(pc[2].number_input("Levels (pallet places per bay)", 1, 8, int(base.layout.pallet_levels), 1,
                                                                 key=k("pallet_lvl")))
                sc.forklifts = int(st.number_input("Forklifts (at the top; walkers use them for pallets)", 1, 10, max(1, int(base.forklifts)), 1,
                                                   key=k("pallet_fk")))
                sc.forklift_speed = float(st.number_input("Forklift speed [m/s]", 0.5, 6.0, float(base.forklift_speed), 0.25, key=k("pallet_fks")))
                sc.pick_from_rack = st.checkbox("Pickers may take single cartons from the rack", base.pick_from_rack, key=k("pallet_pick"),
                                                help="Off: the rack is only a reserve that is refilled to the Shelf (replenishment). "
                                                     "Higher levels take longer (times: rack_pick_level_s, see " + ref("picking") + " / YAML).")
                st.caption(f"{sc.layout.pallet_rows * sc.layout.pallet_positions * sc.layout.pallet_levels} pallet places "
                           f"({sc.layout.pallet_rows} row(s) × {sc.layout.pallet_positions} bays × {sc.layout.pallet_levels} levels); "
                           "one article per place.")
        else:
            sc.layout.aisles = st.slider("Aisles", 4, max(16, base.layout.aisles), base.layout.aisles, key=k("aisles"))
            sc.layout.positions = st.slider("Positions per aisle", 10, max(40, base.layout.positions),
                                            base.layout.positions, key=k("positions"))
    with flow_slot:
        from warehousesim.ui.flowchart import flow_spec
        st.markdown("**Process and strategies (flowchart)**")
        spec_ = flow_spec(sc, {c_: [x[0] for x in v_] for c_, v_ in ch.items()},
                        [x[0] or _name_of(x[1]) for x in rel_options], len(variants))
        fh = st.slider("Flowchart height (px)", 400, 1400, 600, 50, key=k("flow_h"),
                       help="Inside the chart: mouse wheel = zoom, drag = move, buttons: + / - / fit / 100 %.")
        from warehousesim.ui.flowchart import flow_html
        st.iframe(flow_html(spec_), height=int(fh))
    with st.expander(SECTIONS["disruptions"]):
        sc.disruptions.absence_prob = st.slider("Absence per worker and day", 0.0, 0.5, float(d0_.absence_prob), 0.05,
                                                key=k("abs"))
        if not base.walker_only:
            sc.disruptions.forklift_mtbf_h = float(st.slider("Forklift breakdown every … h (0 = off)", 0, 48,
                                                             int(d0_.forklift_mtbf_h), 4, key=k("fk")))
        sc.disruptions.surge_day = int(st.number_input("Demand surge on day (-1 = off)", -1, 60, int(d0_.surge_day),
                                                       key=k("sday")))
        sc.disruptions.surge_factor = st.slider("Surge factor", 1.0, 3.0, float(d0_.surge_factor), 0.25, key=k("sfac"))

    with st.expander(SECTIONS["stock"]):
        from warehousesim.ui import initial_stock as init_ui
        sc = init_ui.render(st, sc, _workload(Scenario(workload=sc.workload, seed=sc.seed).model_dump_json()).skus,
                            _layout(sc.model_dump_json(), _plan_stamp()), _PLAN_DIR / "initial_stock.csv")

    with st.expander(SECTIONS["advanced"]):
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

    with summary_slot:
        ib_, ly_ = sc.inbound, sc.layout
        st.info("  ·  ".join([
            f"**{sc.workload.days} days**, {sc.workload.orders:,} orders, {sc.workload.skus:,} articles",
            (f"goods by truck ({ib_.trucks_per_day}/day, {sc.docks} gate(s), {ib_.buffer_pallets} pallets in IN)" if ib_.trucks and ib_.source == "deliveries"
             else f"goods by truck ({ib_.source}, {sc.docks} gate(s), {ib_.buffer_pallets} pallets in IN)" if ib_.trucks
             else "goods appear at IN (trucks off)"),
            (f"pallet rack {ly_.pallet_rows} rows / {ly_.pallet_rows * ly_.pallet_positions * ly_.pallet_levels} places" if ly_.pallet_rows else "no pallet rack"),
            f"{len(variants)} strategy combination(s)"]))
        if not ly_.pallet_rows and any(x[0] != "shelf_only" for x in ch["storage"]):
            st.warning(f"The 'Inbound: Shelf or pallet rack' strategy has no effect without pallet rows ({ref('layout')}).")
    st.divider()
    st.subheader("Add to the queue")
    qa = st.columns([3, 1, 1, 2])
    prefix = qa[0].text_input("Name (optional)", "", key=k("qprefix"), placeholder="e.g. batching test")
    n_rep = int(qa[1].number_input("Repetitions", 1, 100, 1, key=k("qrep"),
                                   help="Every variant is run with the seeds seed, seed+1, … (same data per seed, so variants "
                                        "can be compared in pairs in KPIs → Compare runs)."))
    qa[2].metric("Runs", len(variants) * n_rep)
    if qa[3].button(f"Add {len(variants) * n_rep} run(s) to the queue", type="primary",
                    disabled=_user_queue_running()):
        qj = st.session_state.setdefault("queue_jobs", [])
        varying = [i for i, opts_ in enumerate([ch["putaway"], ch["dispatching"], ch["routing"], ch["replenishment"], rel_options,
                                                    ch["storage"]])
                   if len(opts_) > 1]
        for combo in variants:
            for rep in range(n_rep):
                s2 = sc.model_copy(deep=True)
                s2.seed = sc.seed + rep
                (s2.strategies.putaway, s2.strategies.dispatching, s2.strategies.routing,
                 s2.strategies.replenishment) = (combo[0][1], combo[1][1], combo[2][1], combo[3][1])
                s2.strategies.release = combo[4][1]
                s2.strategies.storage = combo[5][1]
                parts = [combo[i][0] or rel_name for i in varying]
                label = " / ".join(parts) if parts else "plan"
                label = f"{prefix.strip()} {label}".strip() if prefix.strip() else label
                if n_rep > 1:
                    label += f" (seed {s2.seed})"
                qj.append((label, s2.model_dump_json()))
        st.toast(f"{len(variants) * n_rep} run(s) added. Start the queue in 'Simulation' → '2D view'.")

    with st.expander("… or add all runs of an experiment plan file (Excel / CSV; one row = one run)"):
        from warehousesim.experiments.plan import build_runs, read_plan
        busy = _user_queue_running()
        pf = st.file_uploader("Plan file (columns: run, seeds, base and any parameter path, e.g. strategies.putaway)",
                              type=["csv", "txt", "xlsx"], key="queue_plan", disabled=busy)
        if pf is not None and st.button("Add the runs of this plan", disabled=busy):
            try:
                runs_, errs_ = build_runs(read_plan(pf, pf.name), sc)
            except Exception as e:
                runs_, errs_ = [], [f"File cannot be read: {e}"]
            if errs_:
                st.error("Invalid plan:\n\n" + "\n".join(f"- {x}" for x in errs_))
            else:
                qj = st.session_state.setdefault("queue_jobs", [])
                for r_ in runs_:
                    for sd in r_.seeds:
                        s_ = r_.scenario.model_copy(deep=True)
                        s_.seed = sd
                        qj.append((r_.name if len(r_.seeds) == 1 else f"{r_.name}-s{sd}", s_.model_dump_json()))
                st.toast(f"{sum(len(r_.seeds) for r_ in runs_)} run(s) added from the plan.")

layout = _layout(sc.model_dump_json(), _plan_stamp())

with m_art:
    st.caption("Master data of the articles: where each article is stored (fixed place or chaotic) and how it is handled "
               "(direct / unpack / repack). Saved to assets/article_table.csv and used by every run.")
    from warehousesim.ui import articles as article_editor
    article_editor.render(st, _workload(Scenario(workload=sc.workload, seed=sc.seed).model_dump_json()).skus,
                          _layout(sc.model_dump_json(), _plan_stamp()), _PLAN_DIR / "article_table.csv")

with m_lay:
    c = st.columns(4)
    c[0].metric("Storage slots", f"{layout.n_slots:,}")
    c[1].metric("Volume", f"{layout.slot_vol.sum()/1000:,.0f} m³")
    c[2].metric("Distance inbound → packing", f"{layout.dist(layout.IN, layout.PACK):.0f} m")
    c[3].metric("Mean distance packing → slot", f"{layout.D[layout.PACK, layout.slot_node].mean():.0f} m")
    st.caption("Positions of shelves, walking nodes and zones on the building plan, and the walking graph. "
               "The result is shown in the 'Simulation' tab under '2D view'.")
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
            all_nodes = sorted(shelf_candidates + walking_candidates)
            kind_of = {n: ("shelf" if layout.meta[n]["zone"] == "storage" else "walking") for n in all_nodes}
            node_to_delete = st.selectbox("Node (type to search, shelf or walking)", all_nodes, index=None,
                                          placeholder="e.g. A1_16 or W3_5", key="node_to_delete",
                                          format_func=lambda n: f"{n}  ({kind_of[n]})")
            st.caption("Only this node is removed, together with its connections. Shelves or walking nodes next to it stay. "
                       "Everything else must stay connected to the rest of the warehouse, otherwise deleting is refused.")
            confirm_delete = st.checkbox("Yes, delete this node", key="confirm_node_delete")
            delete_submitted = st.form_submit_button("Delete node")
        if delete_submitted:
            if not node_to_delete:
                st.error("Please choose a node.")
            elif not confirm_delete:
                st.error("Please confirm the deletion.")
            else:
                rest = nx.Graph()
                rest.add_nodes_from(n for n in layout.graph.nodes if n != node_to_delete)
                rest.add_edges_from((a_, b_) for a_, b_ in layout.graph.edges if node_to_delete not in (a_, b_))
                if not nx.is_connected(rest):
                    comps = sorted(nx.connected_components(rest), key=len)[:-1]
                    cut = sorted(n for c_ in comps for n in c_)
                    st.error(f"{node_to_delete} cannot be deleted: {len(cut)} node(s) would lose their connection "
                             f"to the warehouse ({', '.join(cut[:12])}{' …' if len(cut) > 12 else ''}). "
                             "Connect them elsewhere first (walking graph editor) or delete them first.")
                    st.stop()
                deleted = set(mapping["deleted_nodes"])
                deleted.add(node_to_delete)
                mapping["deleted_nodes"] = sorted(deleted)
                mapping["shelf_locations"].pop(node_to_delete, None)
                mapping["walking_locations"].pop(node_to_delete, None)
                if "graph_edges" in mapping:
                    mapping["graph_edges"] = [edge for edge in mapping["graph_edges"]
                                              if node_to_delete not in (edge["from"], edge["to"])]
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
                _save_positions(mapping)
                st.success("Coordinates applied - the simulation uses them now")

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
            _save_positions(mapping)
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
            st.cache_data.clear()
            st.success(f"Saved: {out}")

        st.divider()
        from warehousesim.ui import compartments
        compartments.render(st, mapping, layout, _save_positions, n_skus=sc.workload.skus)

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

with m_real:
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

days = sc.workload.days
from warehousesim import runs as run_store
saved = run_store.list_runs()
ev = horizon = K = run_layout = None
chosen = []
if saved:
    labels = {m["id"]: f"{m['created'].replace('T', ' ')} · {m['name']} · {m['days']} d, {m['orders']:,} orders, seed {m['seed']}"
              for m in saved}
    cur_pick = [i for i in st.session_state.get("results_pick", []) if i in labels]
    if "results_pick" not in st.session_state or (not cur_pick and st.session_state.get("results_pick")):
        cur_pick = [saved[0]["id"]]                                # newest run unless the user chose others
    st.session_state["results_pick"] = cur_pick

    def _select_all():
        st.session_state["results_pick"] = list(labels)

    def _delete_chosen():
        for i_ in st.session_state.get("results_pick", []):
            run_store.delete_run(i_)
        st.session_state["results_pick"] = []
        st.session_state["confirm_del"] = False
        st.cache_data.clear()

    with kpi_head:
        chosen = st.multiselect("Runs to analyse (one run: details; several: comparison in 'Compare runs')", list(labels),
                                format_func=labels.get, key="results_pick")
        bc = st.columns([1, 1, 4])
        bc[0].button("Select all", on_click=_select_all)
        if bc[1].button("Delete selected…", disabled=not chosen):
            st.session_state["confirm_del"] = True
        if st.session_state.get("confirm_del") and chosen:
            st.warning(f"Delete {len(chosen)} saved run(s) including their files in runs/? This cannot be undone.")
            dc = st.columns([1, 1, 4])
            dc[0].button("Yes, delete", type="primary", on_click=_delete_chosen)
            if dc[1].button("Cancel"):
                st.session_state["confirm_del"] = False
                st.rerun()
        if chosen:
            run_id = chosen[0] if len(chosen) == 1 else st.selectbox(
                "Run shown in the detail tabs (Overview, Order, Worker day, Bottlenecks)", chosen, format_func=labels.get)
            meta_, run_json, ev, K = _load_saved(run_id)
            horizon, days = meta_["t_end"], meta_["days"]
            run_layout = _layout(run_json, _plan_stamp())
            st.caption(f"Detail run: **{meta_['name']}** ({meta_['created'].replace('T', ' ')}) · {meta_['days']} days · "
                       f"{meta_['orders']:,} orders · seed {meta_['seed']} · folder runs/{run_id}")
        else:
            st.info("Select at least one saved run.")
else:
    with kpi_head:
        st.info("No saved run yet. Collect runs at the bottom of the 'Simulation run' tab, start them in 'Simulation' → "
                "'2D view'; the results are saved when a run is finished and show up here.")

with k_over:
    if ev is None:
        st.info("No saved run to show yet.")
    else:
        from warehousesim.ui import initial_stock as init_ui
        init_ui.report(st, ev, run_layout)
        c = st.columns(5)
        c[0].metric("Orders shipped", f"{K['orders_shipped']:,}", f"of {K['orders_arrived']:,}")
        c[1].metric("On-time rate", f"{K['on_time_rate']:.1%}")
        c[2].metric("Mean lead time", f"{K['lead_time_h_mean']:.1f} h", f"P95 {K['lead_time_h_p95']:.1f} h")
        c[3].metric("Distance walked", f"{K['walked_km_total']:.0f} km")
        c[4].metric("Short lines", K["lines_short"])
        wt = worker_table(ev, horizon)
        hd = ev[ev.event == "handling"]
        lines_total = int((ev.event == "picked").sum())
        st.subheader("Handling at the shelf (unpack / repack)")
        if len(hd):
            by = hd.groupby("info").duration.agg(lines="size", mean_s="mean", sd_s="std", total_h=lambda x: x.sum() / 3600)
            by["share of pick lines"] = by.lines / max(1, lines_total)
            pick_busy_h = float(wt[wt.role.isin(["picker", "walker"])].busy_h.sum()) or float("nan")
            hc = st.columns([2, 2, 3])
            hc[0].metric("Lines with handling", f"{len(hd):,}", f"{100 * len(hd) / max(1, lines_total):.0f} % of {lines_total:,}")
            hc[1].metric("Handling time", f"{hd.duration.sum() / 3600:.0f} h",
                         f"{100 * hd.duration.sum() / 3600 / pick_busy_h:.0f} % of picker work" if pick_busy_h == pick_busy_h else None)
            hc[2].dataframe(by.round(2), width="stretch")
            st.plotly_chart(px.histogram(hd, x="duration", color="info", nbins=60, barmode="overlay", opacity=0.7,
                                         title="Duration per handled line (s)"), width="stretch")
        else:
            st.caption("No unpack / repack lines in this run (set the shares in 'Simulation run' → Workload).")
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
    from warehousesim.ui import live_server
    jobs = st.session_state.setdefault("queue_jobs", [])             # [(name, scenario json)]
    cur_sig = hash(sc.model_dump_json())
    stale = bool(st.session_state.get("queue_is_baseline")) and st.session_state.get("baseline_sig") != cur_sig
    if (st.session_state.get("live_queue") is None or stale) and not jobs:       # nothing queued: a baseline preview to look at
        qb = live_server.start_queue([("Baseline (preview, not saved)", sc.model_copy(deep=True))], speed=600.0, paused=True, save=False)
        st.session_state.update(live_queue=qb, queue_is_baseline=True, baseline_sig=cur_sig,
                                live_page=qb.page(layout, sc.workload.days * DAY))
    queue = st.session_state.get("live_queue")
    is_base = bool(st.session_state.get("queue_is_baseline"))
    running = queue is not None and not queue.finished and not is_base
    st.caption("Watch the simulation while it is computed. Collect one or more runs in the queue (see the bottom of the "
               "'Simulation run' tab, or an experiment plan file); they run one after another, each one is saved to "
               "'runs/' when it is finished and can then be opened in the KPIs tab. Change the speed or "
               "pause in the player at any moment (1× = real time, up to 10 000×).")
    if is_base:
        bc = st.columns([5, 1])
        bc[0].info("Baseline preview with the current settings (not saved; it restarts by itself when you change a setting). "
                   "As soon as you start a queue of your own it is replaced.")
        if bc[1].button("Restart baseline", help="Start the preview again with the current settings."):
            live_server.stop()
            st.session_state.pop("live_queue", None)
            st.rerun()
    with st.expander("Queue of runs", expanded=not running):
        st.caption("Runs are added at the bottom of the 'Simulation run' tab (strategy variants, or an experiment plan file).")
        if st.button("Clear queue", disabled=running or not jobs):
            jobs.clear()
            st.rerun()
        if jobs:
            st.dataframe(pd.DataFrame({"#": range(1, len(jobs) + 1), "run": [j_[0] for j_ in jobs]}), hide_index=True, width="stretch")

    speeds = {"1× (real time)": 1, "10×": 10, "60×": 60, "300×": 300, "600×": 600, "1000×": 1000, "3600×": 3600,
              "10 000×": 10000, "maximum (no pacing)": 1e9}
    qc = st.columns([2, 1, 1, 3])
    spd = speeds[qc[0].selectbox("Start speed of each run", list(speeds), index=4, disabled=running,
                                 help="Can be changed in the player while it runs.")]
    if qc[1].button("Start queue", type="primary", disabled=running or not jobs):
        live_server.stop()
        qobj = live_server.start_queue([(n_, Scenario.model_validate_json(j_)) for n_, j_ in jobs], speed=spd)
        st.session_state["live_queue"], st.session_state["queue_is_baseline"] = qobj, False
        st.session_state["live_page"] = qobj.page(layout, sc.workload.days * DAY)
        st.rerun()
    if qc[2].button("Stop queue", disabled=not running):
        live_server.stop()
        st.rerun()
    qc[3].caption(f"{len(jobs)} run(s) in the queue" if jobs else "The queue is empty.")

    @st.fragment(run_every=3)
    def _queue_status():
        q_ = st.session_state.get("live_queue")
        if q_ is None or st.session_state.get("queue_is_baseline"):
            return
        df_ = pd.DataFrame(q_.status()).rename(columns={"n": "#", "run_id": "saved as"})
        st.dataframe(df_[["#", "name", "status", "saved as"]], hide_index=True, width="stretch")
        if q_.finished:
            st.success("The queue is finished. Open the results under 'Result shown in KPIs' at the top "
                       "of this tab (reload the page part by clicking anywhere in the app).")
    _queue_status()

    if queue is not None and st.session_state.get("live_page"):
        st.iframe(st.session_state["live_page"], height=720)
    else:
        st.iframe(_idle_page(sc.model_dump_json(), _plan_stamp()), height=720)

with k_cmp:
    if not saved:
        st.info("No saved runs yet.")
    else:
        from warehousesim.analysis.compare import paired_vs_first, summarize
        st.caption("Compare saved runs. Runs whose names differ only by a seed suffix (' (seed 2)') count as repetitions of "
                   "one variant: you get mean ± 95 % interval per variant and the paired difference to the first variant.")
        if len(chosen) < 2:
            st.info("Select at least two runs at the top of the KPIs tab.")
        else:
            raw = run_store.compare_table(list(reversed(chosen)))        # oldest first = order of the queue
            metrics = [m for m in ("on_time_rate", "lead_time_h_mean", "lead_time_h_p95", "walked_km_total",
                                   "aisle_wait_h_total", "putaway_wait_min_mean", "util_picker", "util_driver", "util_packer")
                       if m in raw and raw[m].notna().any()]
            n_seen = int(raw.groupby("variant").seed.nunique().max())
            summ = summarize(raw, metrics)
            st.dataframe(summ.round(3), width="stretch", hide_index=True)
            st.download_button("Download table (CSV)", summ.to_csv(index=False).encode("utf-8"), "run_comparison.csv")
            m_sel = st.selectbox("Metric", metrics, index=metrics.index("walked_km_total") if "walked_km_total" in metrics else 0, key="cmp_metric")
            g = summ[["variant", m_sel, m_sel + " ±95%"]].rename(columns={m_sel + " ±95%": "ci"})
            st.plotly_chart(px.bar(g, x="variant", y=m_sel, error_y="ci" if n_seen > 1 else None,
                                   title=m_sel + (" (mean ± 95 % CI)" if n_seen > 1 else "")), width="stretch")
            if n_seen > 1 and raw.variant.nunique() > 1:
                prec = st.slider("Wanted precision of the difference (half-width of the 95 % CI, % of the difference)", 5, 50, 10, 5)
                st.subheader(f"Difference to the first variant ({raw.variant.iloc[0]}), paired by seed")
                st.dataframe(paired_vs_first(raw, m_sel, prec / 100.0).round(3), width="stretch", hide_index=True)
                st.caption("'clear' = the 95 % interval of the difference does not contain 0. 'Seeds needed' = repetitions "
                           "per variant for the wanted precision (estimate from the spread so far).")
            elif raw.variant.nunique() > 1:
                st.info("One run per variant is only an indication. Run several repetitions (seeds) for intervals and the paired comparison.")

if ev is not None:
    from warehousesim.ui import inspect as ins
    with k_ord:
        shipped = ev[ev.event == "shipped"].order_id.dropna().unique()
        if len(shipped):
            oid = st.selectbox("Order", list(shipped[:2000]), index=min(10, len(shipped) - 1))
            l, r = st.columns([3, 2])
            l.dataframe(ins.order_events(ev, oid), width="stretch", hide_index=True)
            steps = ins.order_steps(ev, oid)
            r.plotly_chart(px.bar(steps, x="Hours", y="Stage", orientation="h", title="Where the time goes"), width="stretch")
        else:
            st.info("No shipped orders in this run.")
    with k_wrk:
        wid = sorted(ev[ev.event == "worker_defined"].worker)
        c = st.columns(2)
        w_sel = c[0].selectbox("Worker", wid)
        d_sel = c[1].number_input("Day ", 0, days, min(1, days))
        fig = ins.worker_gantt(ev, w_sel, int(d_sel))
        if fig:
            st.plotly_chart(fig, width="stretch")
        else:
            st.info("No tasks on this day.")
    with k_bot:
        l, r = st.columns(2)
        l.plotly_chart(px.bar(ins.aisle_wait_by_aisle(ev, run_layout), title="Waiting time at aisle entry (h)"), width="stretch")
        r.plotly_chart(ins.pick_heatmap(ev, run_layout), width="stretch")
else:
    for t_ in (k_ord, k_wrk, k_bot):
        t_.info("No saved run to show yet.")
