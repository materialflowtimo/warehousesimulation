import numpy as np
import pandas as pd
import pytest

from warehousesim.analysis.kpis import kpis, order_table
from warehousesim.api import run
from warehousesim.data.synthetic import generate
from warehousesim.model.layout import (Layout, LayoutConfig)
from warehousesim.model.inventory import Inventory
from warehousesim.scenarios import Scenario
from warehousesim.sim.engine import Warehouse
from warehousesim.strategies import REGISTRY
from warehousesim.ui.replay import Replay
from warehousesim.ui.figures import warehouse_figure


def clean_location_map(tmp_path) -> str:
    """Copy of the node coordinates WITHOUT compartment/node-type settings (those are edited by the user in the UI)."""
    import json
    from pathlib import Path
    d = json.loads((Path(__file__).resolve().parents[1] / "assets" / "shelf_locations.json").read_text("utf-8"))
    for key in ("sublocation_categories", "location_categories", "location_category_assignments",
                "location_sublocation_overrides"):
        d.pop(key, None)
    path = tmp_path / "clean_locations.json"
    path.write_text(json.dumps(d), encoding="utf-8")
    return str(path)


def small(**kw) -> Scenario:
    sc = Scenario(layout=LayoutConfig(aisles=5, positions=8, racking_aisles=2))
    sc.workload.oversize_share, sc.workload.racking_share = 0.03, 0.12
    sc.workload.days, sc.workload.orders, sc.workload.skus = 4, 300, 200
    for k, v in kw.items():
        setattr(sc.strategies, k, v)
    return sc


def test_location_category_and_sublocation_override_resolution(tmp_path):
    lay = Layout(LayoutConfig(aisles=12, positions=22, building_plan=True,
                              racking_aisles=0, hazmat_aisles=0, oversize_nodes=0,
                              plan_location_map=clean_location_map(tmp_path),
                              shelf_slots_per_node={"S": 0, "M": 1}))

    bay_name = "A1_1"
    assert len(lay.resolved_sublocations(bay_name)) == 1       # default node type: one compartment

    lay.location_sublocation_overrides[bay_name] = [
        {"category": "standard", "width_cm": 120.0, "length_cm": 50.0, "height_cm": 70.0},
        {"category": "standard", "width_cm": 80.0, "length_cm": 40.0, "height_cm": 60.0},
        {"category": "standard", "width_cm": 60.0, "length_cm": 30.0, "height_cm": 50.0},
    ]
    resolved = lay.resolved_sublocations(bay_name)

    assert len(resolved) == 3
    assert resolved[0]["width_cm"] == 120.0
    assert resolved[2]["height_cm"] == 50.0


def test_inventory_slot_rejects_different_sku():
    lay = Layout(LayoutConfig())
    inv = Inventory(lay, {"SKU-A": 100.0, "SKU-B": 100.0})
    slot = 0

    inv.claim_space(slot, 100.0)
    inv.add(slot, "SKU-A", 1)

    assert inv.slot_accepts(slot, "SKU-A")
    assert not inv.slot_accepts(slot, "SKU-B")
    with pytest.raises(ValueError, match="different SKU"):
        inv.add(slot, "SKU-B", 1)


def test_layout_uses_two_shelf_sublocations_by_default():
    lay = Layout(LayoutConfig())
    assert lay.shelf_sublocations_per_node == 2
    assert lay.shelf_sublocation_dims_cm == [(100.0, 60.0, 66.0), (100.0, 60.0, 66.0)]


def test_shelf_sublocations_report_article_and_quantity(tmp_path):
    lay = Layout(LayoutConfig(aisles=12, positions=22, building_plan=True, racking_aisles=0,
                              hazmat_aisles=0, oversize_nodes=0, plan_location_map=clean_location_map(tmp_path),
                              shelf_slots_per_node={"S": 0, "M": 1}))
    node = lay.index["A1_1"]
    slots = [slot for slot, slot_node in enumerate(lay.slot_node) if slot_node == node]
    ev = pd.DataFrame([
        {"ts": 0.0, "event": "stock_init", "worker": None, "node": "A1_1",
         "node_to": None, "sku": "SKU-A", "qty": 7, "slot": slots[0], "volume": 700,
         "duration": 0.0, "info": None},
        {"ts": 50.0, "event": "picked", "worker": "picker1", "node": "A1_1",
         "node_to": None, "sku": "SKU-A", "qty": 3, "slot": slots[0], "volume": 300,
         "duration": 0.0, "info": None},
    ])
    rp = Replay(ev, lay)
    states = rp.shelf_sublocation_states(20.0)
    node_states = [state for state in states if state["node_name"] == "A1_1"]

    assert node_states[0]["article_id"] == "SKU-A"
    assert node_states[0]["article_count"] == 7
    assert len(node_states) == 1
    assert 0.0 < node_states[0]["fill"] <= 1.0

    picked_states = rp.shelf_sublocation_states(100.0)
    picked_node_states = [state for state in picked_states if state["node_name"] == "A1_1"]
    assert picked_node_states[0]["article_count"] == 4


def test_detailed_view_maps_storage_fill_by_storage_subset():
    lay = Layout(LayoutConfig(aisles=12, positions=22, racking_aisles=0,
                              hazmat_aisles=0, oversize_nodes=0,
                              shelf_slots_per_bay={"S": 0, "M": 1}))
    rp = Replay(pd.DataFrame(columns=["ts", "event", "worker", "node", "node_to", "sku", "qty", "slot", "volume", "duration", "info"]), lay)
    figure = warehouse_figure(rp, [0.0], detailed_shelf_view=True,
                              shelf_sublocation_count=2,
                              shelf_sublocation_dims_cm=[(100.0, 60.0, 66.0)] * 2)
    assert len(figure.data) >= 6


def test_bay_storage_is_reached_from_walkway_nodes():
    lay = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=2, access_span=1,
                              shelf_slots_per_bay={"S": 0, "M": 1}))
    bay = lay.index["A7_5"]
    access = lay.walk_node_for(bay)
    assert bay != access
    assert lay.meta[lay.names[bay]]["zone"] == "storage"
    assert lay.meta[lay.names[access]]["zone"] in ("walking", "crossaisle")
    assert lay.names[access] in {lay.names[a] for a, _ in lay.bay_access[bay]}


def test_per_location_sublocation_dimensions_resolve():
    lay = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=0,
                              shelf_slots_per_bay={"S": 0, "M": 1}))
    bay = "A7_5"
    lay.location_sublocation_overrides[bay] = [
        {"category": "standard", "width_cm": 120.0, "length_cm": 50.0, "height_cm": 70.0},
        {"category": "standard", "width_cm": 80.0, "length_cm": 40.0, "height_cm": 60.0},
    ]
    resolved = lay.resolved_sublocations(bay)
    assert len(resolved) == 2
    assert resolved[0]["width_cm"] == 120.0
    assert resolved[1]["height_cm"] == 60.0


def test_layout_connected_and_sized():
    lay = Layout(LayoutConfig())
    area = {a: int((lay.slot_area == a).sum()) for a in ("shelf", "racking", "oversize")}
    assert area == {"shelf": 8400, "racking": 1500, "oversize": 112} and lay.n_slots == 10_012
    assert lay.slot_oversize.sum() == 112 and lay.GB != lay.PROD
    assert np.isfinite(lay.D).all()
    assert lay.dist(lay.IN, lay.PACK) > 0
    p = lay.path(lay.IN, lay.RET)
    assert p[0] == lay.IN and p[-1] == lay.RET


def test_merged_layout_walk_graph_keeps_bays_connected():
    lay = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=2,
                              shelf_slots_per_bay={"S": 0, "M": 1}))
    assert lay.graph
    assert lay.walk_graph
    assert all(b in lay.bay_access for b in lay.bay_access)
    assert lay.names[lay.walk_node_for(lay.index["A7_5"])] in {"W4_4", "W4_5", "W4_6"}


def test_bay_category_assignment_is_persistent(tmp_path):
    lay = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=0,
                              shelf_slots_per_bay={"S": 0, "M": 1}))
    bay = "A7_5"
    lay.location_category_assignments[bay] = "wide"
    lay.location_sublocation_overrides[bay] = [
        {"category": "wide", "width_cm": 180.0, "length_cm": 60.0, "height_cm": 66.0}
    ]
    mapping = {
        "location_category_assignments": lay.location_category_assignments,
        "location_sublocation_overrides": lay.location_sublocation_overrides,
    }
    path = tmp_path / "categories.json"
    path.write_text(__import__("json").dumps(mapping), encoding="utf-8")
    loaded = __import__("json").loads(path.read_text(encoding="utf-8"))
    assert loaded["location_category_assignments"][bay] == "wide"


def test_bay_grid_category_defaults():
    lay = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=2,
                              shelf_slots_per_bay={"S": 0, "M": 1}))
    bay = "A7_5"
    resolved = lay.resolved_sublocations(bay)
    assert len(resolved) == 1
    assert all(value["width_cm"] == 100.0 for value in resolved)


def test_bay_grid_storage_slots_are_attached_to_bays():
    lay = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=2,
                              shelf_slots_per_bay={"S": 0, "M": 1}))
    bay_nodes = [i for i, name in enumerate(lay.names) if lay.meta[name]["zone"] == "storage"]
    assert bay_nodes
    assert all(lay.slot_node[i] in bay_nodes for i in range(lay.n_slots) if lay.slot_area[i] != "oversize")


def test_deterministic():
    a, _ = run(small())
    b, _ = run(small())
    pd.testing.assert_frame_equal(a, b)


def test_invariants():
    ev, wh = run(small())
    inv = wh.inv
    assert (inv.free >= -1e-6).all() and (inv.free <= wh.layout.slot_vol + 1e-6).all()
    for sku, d in inv.sku_slots.items():
        assert all(q > 0 for q in d.values())
    assert all(v >= 0 for v in inv.reserved.values())
    # every task that started also ended
    assert (ev.event == "task_start").sum() == (ev.event == "task_end").sum()
    # legal order lifecycle: arrived <= released <= packed <= shipped
    ot = order_table(ev).dropna(subset=["shipped"])
    assert (ot.arrived <= ot.released).all() and (ot.released <= ot.shipped).all()
    cu = ot[ot.kind == "customer"]
    assert (cu.released <= cu.packed).all() and (cu.packed <= cu.shipped).all()
    assert ot.packed[ot.kind == "production"].isna().all()                # production goes via Gitterbox, not packing
    # stock conservation: initial + stored - picked == final stock
    q = lambda e: ev[ev.event == e].qty.sum()  # noqa: E731
    final = sum(sum(d.values()) for d in inv.sku_slots.values())
    assert final == q("stock_init") + q("stored") - q("picked")


@pytest.mark.parametrize("cat,names", [(c, [n for n in r if n not in ("replay", "external", "ware_ops")]) for c, r in REGISTRY.items()])
def test_every_strategy_runs(cat, names):
    for n in names:
        spec = {"name": n, "interval_min": 30} if n == "wave" else n
        ev, wh = run(small(**{cat: spec}))
        assert kpis(ev, wh.t_end)["orders_shipped"] > 250


def test_hazmat_only_in_hazmat_aisles():
    ev, wh = run(small())
    lay, hz = wh.layout, wh.hazmat
    assert any(hz.values())
    for sku, d in wh.inv.sku_slots.items():
        for slot in d:
            assert bool(lay.slot_hazmat[slot]) == bool(hz[sku])


def test_replenishment_moves_reserve_to_forward():
    ev, wh = run(small())
    assert (ev.event == "replenished").sum() > 0
    sc = small(replenishment="none")
    ev0, _ = run(sc)
    assert (ev0.event == "replenished").sum() == 0


def test_aisle_capacity_creates_waiting():
    sc = small()
    sc.aisle_capacity = 1
    sc.workload.orders = 1200
    ev1, _ = run(sc)
    sc.aisle_capacity = 0
    ev0, _ = run(sc)
    assert (ev1.event == "aisle_wait").sum() > 0
    assert (ev0.event == "aisle_wait").sum() == 0


def test_pack_stations_limit():
    sc = small()
    sc.pack_stations = 1
    sc.workload.orders = 1200
    ev, _ = run(sc)
    assert (ev.event == "pack_wait").sum() > 0


def test_batch_release_reduces_pick_tasks():
    ev1, _ = run(small(release={"name": "batch", "interval_min": 10, "max_orders": 4}))
    ev0, _ = run(small(release="immediate"))
    n = lambda e: ((e.event == "task_created") & (e["info"] == "pick")).sum()  # noqa: E731
    assert n(ev1) < n(ev0)
    ot = order_table(ev1).dropna(subset=["shipped"])
    assert len(ot) > 250


def test_sweep_and_ci():
    from warehousesim.experiments.runner import paired_diff, summarize, sweep
    df = sweep(small(), {"strategies.putaway": ["random", "nearest"]}, seeds=(1, 2, 3), processes=1)
    assert len(df) == 6
    s = summarize(df, ["strategies.putaway"])
    assert "walked_km_total_ci" in s and (s.n == 3).all()
    pd_ = paired_diff(df, ["strategies.putaway"], ("random",), "walked_km_total")
    assert len(pd_) == 2


def test_wms_roundtrip_validate_calibrate(tmp_path):
    from warehousesim.analysis.validation import validate
    from warehousesim.data.calibration import calibrate_times
    from warehousesim.data.fake_real import make
    from warehousesim.data.wms import import_wms, scenario_for
    make(tmp_path, days=4, orders=300)
    wl, real, rep = import_wms(tmp_path)
    assert wl.orders.order_id.nunique() == 300 and len(wl.skus) == 2000 and real.tasks is not None
    base = scenario_for(wl, Scenario().with_staffing(3, 1, 2))
    base.strategies.release = {"name": "batch", "interval_min": 20, "max_orders": 3}
    ev, _ = run(base, wl)
    v0 = validate(real, ev)
    base.times, _ = calibrate_times(base, wl, real.tasks, iterations=3)
    v1 = validate(real, run(base, wl)[0])
    assert v1.tasks.rel_error.mean() < v0.tasks.rel_error.mean()


def test_import_reports_bad_rows(tmp_path):
    from warehousesim.data.fake_real import make
    from warehousesim.data.wms import import_wms
    make(tmp_path, days=3, orders=100)
    df = pd.read_csv(tmp_path / "orders.csv")
    df.loc[0, "qty"] = 0
    df.loc[1, "sku"] = "UNKNOWN"
    df.to_csv(tmp_path / "orders.csv", index=False)
    _, _, rep = import_wms(tmp_path)
    assert any("dropped 2" in m for m in rep.messages)


def test_replay_putaway_follows_decisions(tmp_path):
    from warehousesim.data.fake_real import make
    from warehousesim.data.wms import import_wms, scenario_for
    make(tmp_path, days=3, orders=200)
    wl, real, _ = import_wms(tmp_path)
    sc = scenario_for(wl, Scenario(layout=LayoutConfig()).with_staffing(3, 1, 2))
    sc.strategies.putaway = {"name": "replay", "path": str(tmp_path / "putaways.csv")}
    ev, _ = run(sc, wl)
    rec = pd.read_csv(tmp_path / "putaways.csv").set_index("key").node
    st = ev[(ev.event == "stored") & ev["info"].isin(rec.index)]
    assert len(st) > 50
    assert (st.node.values == rec.loc[st["info"]].values).mean() > 0.9


def test_disruptions():
    base = small()
    base.workload.orders = 600
    ev0, _ = run(base)
    sc = base.model_copy(deep=True)
    sc.disruptions.absence_prob = 0.4
    sc.disruptions.forklift_mtbf_h = 6
    sc.disruptions.surge_day, sc.disruptions.surge_factor = 1, 2.0
    ev1, _ = run(sc)
    assert (ev1.event == "worker_absent").sum() > 0 and (ev1.event == "forklift_down").sum() > 0
    assert (ev1.event == "order_arrived").sum() > (ev0.event == "order_arrived").sum()


def test_min_staffing_and_inspect():
    from warehousesim.experiments.optimize import min_staffing
    from warehousesim.ui import inspect as ins
    sc = small()
    sc.workload.orders = 500
    t, best = min_staffing(sc, pickers=(1, 3), drivers=(1,), packers=(1,), seeds=(1,), target_on_time=0.9)
    assert best is not None and best.heads == 3 + 0 or best.heads >= 3
    ev, wh = run(sc)
    ot = order_table(ev)
    oid = ot[(ot.kind == "customer") & ot.shipped.notna()].index[0]
    assert len(ins.order_events(ev, oid)) >= 5 and len(ins.order_steps(ev, oid)) >= 3
    assert ins.pick_heatmap(ev, wh.layout) is not None


def test_full_turnover_ranks_fast_movers_closer():
    import numpy as np
    sc = small(putaway="full_turnover")
    ev, wh = run(sc)
    lay = wh.layout
    st = ev[ev.event == "stored"]
    d = st.slot.map(lambda s: lay.D[lay.PACK, lay.slot_node[int(s)]])
    pct = st.sku.map(wh.static_pct)
    assert len(st) > 30 and np.corrcoef(pct, d)[0, 1] > 0.3     # slower movers end up farther away
    assert 0.0 <= min(wh.static_pct.values()) and max(wh.static_pct.values()) <= 1.0


def test_oversize_zone_and_dimension_fit():
    ev, wh = run(small())
    lay = wh.layout
    assert any(wh.oversize.values())
    for sku, d in wh.inv.sku_slots.items():
        for slot in d:
            assert bool(lay.slot_oversize[slot]) == bool(wh.oversize[sku])            # oversize only in oversize area
            u = wh.udims[sku]
            assert all(u[i] <= lay.slot_dims[slot, i] + 1e-6 for i in range(3))     # unit fits the slot
    assert ((ev.event == "picked") & (ev["info"] == "oversize")).sum() > 0
    # orders with oversize lines are still shipped (both parts must reach packing)
    big = ev[(ev.event == "picked") & (ev["info"] == "oversize")].order_id.unique()
    shipped = set(ev[ev.event == "shipped"].order_id)
    assert len(big) > 0 and sum(o in shipped for o in big) >= 0.9 * len(big)


def test_scenario_files_extends_overrides_dump(tmp_path):
    import pytest
    import yaml

    from warehousesim.config import SCENARIO_DIR, apply_overrides, crew_from, dump_yaml
    base = Scenario.from_yaml(SCENARIO_DIR / "baseline.yaml")
    assert base == Scenario()                                        # file holds exactly the code defaults
    assert Scenario.model_validate(yaml.safe_load(dump_yaml(base))) == base      # dump round-trips
    quick = Scenario.from_yaml(SCENARIO_DIR / "quick.yaml")          # extends: baseline.yaml
    assert quick.workload.days == 7 and quick.workload.orders == 2000 and quick.layout.aisles == 10
    sc = apply_overrides(base, "layout:\n  oversize_nodes: 12\ntimes:\n  pick_base: 25\n")
    assert sc.layout.oversize_nodes == 12 and sc.times.pick_base == 25 and sc.times.pack_base == base.times.pack_base
    with pytest.raises(Exception):
        apply_overrides(base, "layout:\n  gibtsnicht: 3\n")           # typos fail loudly
    assert crew_from(base) == (3, 2, 2, 1)
    (tmp_path / "a.yaml").write_text("name: a\nseed: 5\n")
    (tmp_path / "b.yaml").write_text("extends: a.yaml\nworkload: {days: 3}\n")
    b = Scenario.from_yaml(tmp_path / "b.yaml")
    assert b.name == "a" and b.seed == 5 and b.workload.days == 3


def test_experiment_plan_csv_xlsx_errors(tmp_path):
    import io

    from warehousesim.experiments.plan import build_runs, execute, read_plan, results_xlsx, summarize_runs, template_files
    base = small()
    base.workload.orders = 200
    # semicolon CSV with decimal comma, strategy parameters, staffing
    csv = "run;replications;strategies.putaway;strategies.release;staffing;workload.return_rate\n" \
          "a;2;;;;0,03\nb;1;abc;batch(max_orders=3, interval_min=20);2/1/1;\n"
    plan = read_plan(io.StringIO(csv), "plan.csv")
    runs, errs = build_runs(plan, base)
    assert not errs and [r.seeds for r in runs] == [[1, 2], [1]]
    assert runs[0].scenario.workload.return_rate == 0.03
    assert runs[1].scenario.strategies.release == {"name": "batch", "max_orders": 3, "interval_min": 20}
    df = execute(runs)
    summ = summarize_runs(df, runs)
    assert len(df) == 3 and list(summ.run) == ["a", "b"] and "on_time_rate" in summ
    assert len(results_xlsx(plan, summ, df)) > 1000
    # Excel round trip of the shipped template
    _, xlsx = template_files()
    p2 = read_plan(io.BytesIO(xlsx), "plan.xlsx")
    r2, e2 = build_runs(p2, base)
    assert not e2 and len(r2) == 6
    # all problems are reported with row numbers
    bad = read_plan(io.StringIO("run,strategies.putaway,layout.gibtsnicht,staffing\nx,nope,1,\ny,abc,,3/1\n"), "b.csv")
    _, errs = build_runs(bad, base)
    assert len(errs) == 2 and "Row 2" in errs[0] and "Row 3" in errs[1]


def test_racking_shelf_areas_and_forklift_picks():
    ev, wh = run(small())
    lay = wh.layout
    assert set(wh.area.values()) == {"shelf", "racking", "oversize"}
    for sku, d in wh.inv.sku_slots.items():
        for slot in d:
            a = lay.slot_area[slot]
            assert a == wh.area[sku] or (wh.area[sku] == "shelf" and a == "racking")   # shelf SKUs: pallets may be reserve
    # racking/oversize goods are picked by a forklift driver only
    pf = ev[(ev.event == "task_end") & (ev["info"] == "pick_forklift")]
    assert len(pf) > 0 and set(pf.worker.str.rstrip("0123456789")) == {"driver"}
    assert ((ev.event == "picked") & (ev["info"] == "racking")).sum() > 0


def test_heavy_parts_are_picked_in_teams_with_trolley():
    sc = small()
    sc.heavy_kg = 5.0                                   # many heavy parts
    ev, wh = run(sc)
    tp = ev[(ev.event == "task_start") & (ev["info"] == "pick_team")]
    asst = ev[(ev.event == "task_start") & (ev["info"] == "assist")]
    assert len(tp) > 0 and len(tp) == len(asst)
    m = tp.merge(asst, on="entity_id")
    assert (m.worker_x != m.worker_y).all()             # a second person helps
    assert wh.trolleys_free == sc.trolleys               # trolleys come back
    # both are busy for exactly the same time
    te = ev[(ev.event == "task_end") & ev.entity_id.isin(tp.entity_id)]
    d = te.groupby("entity_id").duration.nunique()
    assert (d == 1).all()
    # with no trolley nobody can do it
    sc0 = small()
    sc0.heavy_kg, sc0.trolleys = 5.0, 0
    ev0, _ = run(sc0)
    assert ((ev0.event == "task_end") & (ev0["info"] == "pick_team")).sum() == 0


def test_depalletizing_and_pallets_into_racking():
    ev, wh = run(small())
    dp = ev[ev.event == "depalletized"]
    assert len(dp) > 0
    st = ev[(ev.event == "task_end") & (ev["info"] == "putaway_shelf")]
    assert len(st) > 0 and set(st.worker.str.rstrip("0123456789")) == {"receiver"}
    pallets = ev[(ev.event == "task_end") & (ev["info"] == "putaway")]
    assert set(pallets.worker.str.rstrip("0123456789")) <= {"driver"}             # pallets only with forklift
    assert wh.fwd_incoming and all(v == 0 for v in wh.fwd_incoming.values())      # everything was shelved


def test_production_orders_via_gitterboxen():
    sc = small()
    sc.gitterboxen = 2                                    # scarce boxes -> orders wait for one
    ev, wh = run(sc)
    ot = order_table(ev)
    prod = ot[ot.kind == "production"]
    assert len(prod) > 20 and prod.shipped.notna().all() and prod.packed.isna().all()
    assert (ev.event == "gb_wait").sum() > 0
    assert wh.gb_free == 2 and not wh.gb_queue            # all boxes returned, nothing stuck
    dl = ev[(ev.event == "task_end") & (ev["info"] == "deliver")]
    assert len(dl) == len(prod) and set(dl.worker.str.rstrip("0123456789")) == {"driver"}
    k = kpis(ev, wh.t_end)
    assert k["orders_production"] == len(prod) and "lead_time_h_mean_customer" in k


def test_bay_grid_access_only_from_walkway_nodes():
    lay = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=2, access_span=1))
    bays = set(lay.bay_access)
    assert bays and all(lay.slot_node[i] in bays or lay.slot_oversize[i] for i in range(lay.n_slots))
    b = lay.index["A7_5"]
    acc = {lay.names[a] for a, _ in lay.bay_access[b]}
    assert acc == {"W4_4", "W4_5", "W4_6"}                       # in front and one neighbour each side
    # a bay is a leaf: paths never run through it, distance = walk to best access node + reach
    p = [lay.names[i] for i in lay.path(lay.IN, b)]
    assert p[-1] == "A7_5" and p[-2] in acc and not any(x.startswith("A") for x in p[:-1])
    a_best = lay.access_node(lay.IN, b)
    reach = dict(lay.bay_access[b])[a_best]
    assert abs(lay.D[lay.IN, b] - (lay.D[lay.IN, a_best] + reach)) < 1e-9
    # bay to bay of the same aisle leads out through the walkway (no shortcut through the shelf)
    b2 = lay.index["A8_6"]
    assert lay.D[b, b2] > lay.cfg.bay_offset * 2 - 1e-9
    # only straight access: neighbours are NOT access points
    lay0 = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=2, access_span=0))
    assert [lay0.names[a] for a, _ in lay0.bay_access[lay0.index["A7_5"]]] == ["W4_5"]


def test_workers_stand_at_access_nodes_when_picking():
    ev, wh = run(small())
    lay = wh.layout
    mv = ev[ev.event == "move"]
    access_nodes = {lay.names[a] for acc in lay.bay_access.values() for a, _ in acc}
    to_access = mv[mv.node_to.isin(access_nodes)]
    assert len(to_access) > 0
    d = to_access.head(200)
    for r in d.itertuples():                                      # logged distance = grid distance incl. reach
        assert abs(float(r.info.rstrip("m")) - lay.D[lay.index[r.node], lay.index[r.node_to]]) < 0.06
    picked = ev[ev.event == "picked"].node.dropna()
    assert picked.str.startswith(("A", "OV")).all()               # picks happen at bays / oversize places


def _compartment_layout(tmp_path):
    """Plan layout whose location map defines node types A (2 small, 1 medium, 2 large) and C (3 small, 3 medium)."""
    import json
    from pathlib import Path
    base = json.loads((Path(__file__).resolve().parents[1] / "assets" / "shelf_locations.json").read_text("utf-8"))
    base.update({
        "sublocation_categories": {"small": {"name": "Small", "width_cm": 60, "length_cm": 40, "height_cm": 40},
                                   "medium": {"name": "Medium", "width_cm": 100, "length_cm": 60, "height_cm": 66},
                                   "large": {"name": "Large", "width_cm": 120, "length_cm": 80, "height_cm": 100}},
        "location_categories": {
            "standard": {"name": "Standard", "sublocations": [{"category": "medium", "overrides": {}}]},
            "A": {"name": "A", "sublocations": [{"category": c, "overrides": {}}
                                                for c in ["small", "small", "medium", "large", "large"]]},
            "C": {"name": "C", "sublocations": [{"category": c, "overrides": {}}
                                                for c in ["small"] * 3 + ["medium"] * 3]}},
        "location_category_assignments": {"A5_1": "A", "A5_2": "C"}})
    path = tmp_path / "locations.json"
    path.write_text(json.dumps(base), encoding="utf-8")
    return Layout(LayoutConfig(aisles=12, positions=22, building_plan=True, racking_aisles=2, hazmat_aisles=1,
                               oversize_nodes=0, plan_location_map=str(path), compartment_slots=True))


def test_compartments_become_one_slot_each(tmp_path):
    lay = _compartment_layout(tmp_path)
    slots = lambda n: np.flatnonzero(lay.slot_node == lay.index[n])  # noqa: E731
    a, c, plain = slots("A5_1"), slots("A5_2"), slots("A5_3")
    assert len(a) == 5 and len(c) == 6 and len(plain) == 1          # unassigned node: default type, one compartment
    assert list(lay.slot_type[a]) == ["small", "small", "medium", "large", "large"]
    assert lay.slot_vol[a[0]] == pytest.approx(60 * 40 * 40 / 1000)
    assert list(lay.slot_dims[a[4]]) == [120, 100, 80]
    assert [lay.slot_sublocation_names[int(s)] for s in a] == [f"A5_1-{k}" for k in range(1, 6)]
    assert (lay.slot_area[a] == "shelf").all()


def test_compartment_mode_simulation_keeps_one_sku_per_compartment(tmp_path):
    lay = _compartment_layout(tmp_path)
    sc = Scenario(layout=lay.cfg)
    sc.workload.days, sc.workload.orders, sc.workload.skus = 3, 200, 150
    from warehousesim.data.synthetic import generate
    ev, wh = run(sc, generate(sc.workload, sc.seed), lay)
    held = wh.inv.slot_sku
    stock = {slot: [s for s, d in wh.inv.sku_slots.items() if slot in d] for slot in held}
    assert all(len(v) <= 1 for v in stock.values())
    rp = Replay(ev, lay)
    states = [x for x in rp.shelf_sublocation_states(2 * 3600) if x["node_name"] == "A5_1"]
    assert len(states) == 5 and all(0.0 <= x["fill"] <= 1.0 for x in states)


def test_compartment_helpers():
    from warehousesim.ui import compartments as cp
    m = {}
    cp.ensure_defaults(m)
    assert len(m["location_categories"]["standard"]["sublocations"]) == 1
    cp.assign_type(m, ["A5_1", "A5_2"], "A")
    cp.assign_type(m, ["A5_2"], "standard")
    assert m["location_category_assignments"] == {"A5_1": "A"}
    subs = cp.sublocations_from_counts({"small": 2, "medium": 1, "large": 2})
    assert cp.type_counts({"sublocations": subs}) == {"small": 2, "medium": 1, "large": 2}


def _walker_scenario(tmp_path, release, **overrides):
    """Plan scenario, walkers only; every shelf node gets 6 compartments so that all SKUs have room."""
    import json
    from pathlib import Path
    from warehousesim.config import SCENARIO_DIR
    base = json.loads((Path(__file__).resolve().parents[1] / "assets" / "shelf_locations.json").read_text("utf-8"))
    cat = {"category": "m", "overrides": {}}
    base.update(sublocation_categories={"m": {"name": "M", "width_cm": 100, "length_cm": 60, "height_cm": 66}},
                location_categories={"standard": {"name": "S", "sublocations": [cat]},
                                     "X": {"name": "X", "sublocations": [cat] * 6}},
                location_category_assignments={n: "X" for n in base["shelf_locations"]})
    path = tmp_path / "loc.json"
    path.write_text(json.dumps(base), encoding="utf-8")
    sc = Scenario.from_yaml(SCENARIO_DIR / "plan.yaml")
    sc.workload.days, sc.workload.orders = 3, 300
    sc.layout.plan_location_map = str(path)
    sc.strategies.release = release
    for k, v in overrides.items():
        if k.startswith("workload."):
            setattr(sc.workload, k.split(".", 1)[1], v)
        else:
            setattr(sc, k, v)
    from warehousesim.data.synthetic import generate
    ev, wh = run(sc, generate(sc.workload, sc.seed), Layout(sc.layout))
    return sc, ev, wh


def test_walker_only_has_no_forklift_or_packing_work(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    done = set(ev[ev.event == "task_end"]["info"])
    assert done <= {"pick", "putaway_shelf", "depalletize", "return_check", "deliver"}
    assert {w.role for w in wh.workers} == {"picker", "receiver"}
    assert (ev.event == "shipped").sum() == (ev.event == "order_arrived").sum() > 0


def test_pick_list_batch_size_groups_orders_into_tours(tmp_path):
    tours = lambda ev: int(((ev.event == "task_end") & (ev["info"] == "pick")).sum())  # noqa: E731
    _, ev1, _ = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    big = dict(bin_volume_l=1e9, bin_kg=1e9, trolley_volume_l=1e9, trolley_kg=1e9)       # capacity not binding
    _, ev4, _ = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 4, "max_wait_min": 20}, **big)
    assert tours(ev1) == (ev1.event == "order_released").sum()          # size 1: one tour per order
    assert tours(ev4) < tours(ev1) * 0.6
    assert (ev4.event == "shipped").sum() == (ev4.event == "order_arrived").sum()   # nothing stays on the list


def test_pick_list_releases_only_at_scheduled_times(tmp_path):
    _, ev, _ = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 3, "sort": "due_date",
                                           "release_times": [8, 11, 14]})
    hours = {round(t % 86400 / 3600, 2) for t in ev[ev.event == "order_released"].ts}
    assert hours <= {8.0, 11.0, 14.0} and hours


def test_pick_list_validates_parameters():
    with pytest.raises(ValueError):
        REGISTRY["release"]["pick_list"](batch_size=0)
    with pytest.raises(ValueError):
        REGISTRY["release"]["pick_list"](batch_method="random")


def test_order_structure_spans_the_configured_ranges():
    from warehousesim.data.synthetic import SyntheticConfig, generate
    cfg = SyntheticConfig(days=3, orders=600, skus=300, production_share=0.0,
                          lines_dist="uniform", qty_dist="uniform")
    o = generate(cfg, 1).orders
    lines = o.groupby("order_id").size()
    assert lines.min() == 1 and lines.max() == 20 and o.qty.min() == 1 and o.qty.max() <= 50
    assert o.groupby("order_id").sku.nunique().eq(lines).all()      # one line per article within an order
    with pytest.raises(ValueError):
        generate(SyntheticConfig(days=1, orders=5, skus=50, lines_dist="zipf"), 1)


def test_external_routing_and_dispatching_hooks(tmp_path):
    import sys
    (tmp_path / "ext_algos.py").write_text(
        "def reverse(sim, start, stops, **kw):\n    return list(reversed(stops))\n"
        "def bad(sim, start, stops, **kw):\n    return stops[:-1]\n"
        "def last(sim, worker, tasks, **kw):\n    return tasks[-1]\n"
        "def pairs(sim, orders, batch_size, **kw):\n    ids = [o['id'] for o in orders]\n"
        "    return [ids[i:i + 2] for i in range(0, len(ids) - len(ids) % 2, 2)]\n", encoding="utf-8")
    sys.path.insert(0, str(tmp_path))
    try:
        from warehousesim.strategies import make
        stops = [(1, "a", 1, "o"), (2, "b", 1, "o"), (3, "c", 1, "o")]
        assert make("routing", {"name": "external", "function": "ext_algos:reverse"}).order(None, 0, stops) == stops[::-1]
        with pytest.raises(ValueError, match="every given stop"):
            make("routing", {"name": "external", "function": "ext_algos:bad"}).order(None, 0, stops)
        with pytest.raises(ImportError):
            make("routing", {"name": "external", "function": "no_such_module:f"})
        tasks = [object(), object()]
        assert make("dispatching", {"name": "external", "function": "ext_algos:last"}).select(None, None, tasks) is tasks[1]
        sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 2,
                                                 "batch_method": "external:ext_algos:pairs", "max_wait_min": 20},
                                      bin_volume_l=1e9, bin_kg=1e9, trolley_volume_l=1e9, trolley_kg=1e9)
        picks = int(((ev.event == "task_end") & (ev["info"] == "pick")).sum())
        assert picks <= (ev.event == "order_arrived").sum() * 0.75         # customer orders in pairs (production orders go alone)
    finally:
        sys.path.remove(str(tmp_path))
        sys.modules.pop("ext_algos", None)


def test_ware_ops_export_shapes_and_id_map(tmp_path):
    from warehousesim.integrations import ware_ops as wo
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    orders = [{"id": "O1", "ts": 10.0, "due": 99.0, "lines": [("SKU00001", 3), ("SKU00002", 1)]}]
    data = wo.export_all(wh, orders)
    o = data["orders"][0]
    assert o["order_id"] == 0 and len(o["order_positions"]) == 2 and o["order_positions"][0]["amount"] == 3
    skus = data["maps"]["skus"]
    assert skus.to_str[o["order_positions"][0]["article_id"]] == "SKU00001"
    assert {"article_id", "weight", "volume", "length", "width", "height"} <= set(data["articles"][0])
    assert data["layout"]["distance_matrix"].shape[0] == len(wh.layout.names)
    assert data["storage"] and {"x", "y", "article_id", "amount"} <= set(data["storage"][0])
    if wo.library_available():                       # Python 3.13 environment with ware_ops_algos
        assert wo.require_library().__name__ == "ware_ops_algos"
    else:
        with pytest.raises(ImportError, match="3.13"):
            wo.require_library()


@pytest.mark.skipif(not __import__("importlib.util").util.find_spec("ware_ops_algos"),
                    reason="ware_ops_algos not installed (Python 3.13 environment)")
@pytest.mark.parametrize("algorithm", ["s_shape", "return", "midpoint", "largest_gap", "nearest_neighbour", "u_shape",
                                       "pick_list"])
def test_ware_ops_routing_visits_every_stop_without_fallback(tmp_path, algorithm):
    from warehousesim.strategies import make
    routing = make("routing", {"name": "ware_ops", "algorithm": algorithm})
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    sim, lay = wh, wh.layout
    shelf = [i for i in range(lay.n_slots) if lay.slot_area[i] == "shelf"]
    rng = np.random.default_rng(3)
    for _ in range(25):
        slots = rng.choice(shelf, size=int(rng.integers(2, 15)), replace=False)
        stops = [(int(s), f"SKU{int(s):05d}", 1, "o") for s in slots]
        out = routing.order(sim, lay.PACK, stops)
        assert sorted(map(id, out)) == sorted(map(id, stops))
    assert routing.fallbacks == 0


@pytest.mark.skipif(not __import__("importlib.util").util.find_spec("ware_ops_algos"),
                    reason="ware_ops_algos not installed (Python 3.13 environment)")
def test_ware_ops_grid_maps_our_walkway_to_aisles_and_positions():
    from warehousesim.integrations.ware_ops_grid import WareOpsGrid
    lay = Layout(LayoutConfig(aisles=12, positions=22, building_plan=True, racking_aisles=0, hazmat_aisles=1,
                              oversize_nodes=0))
    g = WareOpsGrid(lay)
    assert g.tuple_of["W3_5"] == (3, 5) and g.tuple_of["FX3"] == (3, 0) and g.tuple_of["BX3"] == (3, 23)
    assert g.tuple_of["PACK"][0] == 0                                        # halls: aisle 0
    assert g.closest_node_to_start[1] == g.min_pos
    assert g.distance_matrix.shape[0] == len(g.names)
    d = g.distance_matrix.at[(1, 1), (1, 2)] if (1, 1) in g.node_to_idx else None
    assert d is None or d > 0


def test_ware_ops_routing_without_library_gives_clear_error():
    from warehousesim.integrations import ware_ops as wo
    from warehousesim.strategies import make
    if wo.library_available():
        pytest.skip("library is installed")
    with pytest.raises(ImportError, match="3.13"):
        make("routing", {"name": "ware_ops", "algorithm": "s_shape"})


@pytest.mark.skipif(not __import__("importlib.util").util.find_spec("ware_ops_algos"),
                    reason="ware_ops_algos not installed (Python 3.13 environment)")
@pytest.mark.parametrize("params", [
    {"algorithm": "fifo"}, {"algorithm": "due_date"}, {"algorithm": "random"},
    {"algorithm": "seed"}, {"algorithm": "seed", "seed": "closest_to_depot", "similarity": "min_distance"},
    {"algorithm": "clark_wright", "routing": "s_shape", "time_limit": 5}])
def test_ware_ops_batching_groups_waiting_orders(tmp_path, params):
    from warehousesim.integrations.ware_ops_batching import group
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    orders = []
    for i in range(9):
        skus = list(wh.inv.sku_slots)[i * 3:i * 3 + 3]
        orders.append(dict(id=i, due=3600.0 * (i + 1), t=float(i), lines=[(k, 1) for k in skus]))
    groups = group(wh, orders, 3, **params)
    ids = sorted(i for g in groups for i in g)
    assert ids == list(range(9))                       # every order exactly once
    assert all(1 <= len(g) <= 3 for g in groups)


def test_ware_ops_batch_method_without_library_gives_clear_error():
    from warehousesim.integrations import ware_ops as wo
    from warehousesim.strategies import make
    if wo.library_available():
        pytest.skip("library is installed")
    rel = make("release", {"name": "pick_list", "batch_size": 3, "batch_method": "ware_ops"})
    with pytest.raises(ImportError, match="3.13"):
        rel.external(None, [], 3)


@pytest.mark.skipif(not __import__("importlib.util").util.find_spec("ware_ops_algos"),
                    reason="ware_ops_algos not installed (Python 3.13 environment)")
@pytest.mark.parametrize("rule", ["fifo", "spt", "lpt", "edd", "erd", "ms", "mdd", "edd_spt"])
def test_ware_ops_dispatching_runs_and_picks_by_rule(tmp_path, rule):
    from warehousesim.api import run
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    sc.strategies.dispatching = {"name": "ware_ops", "rule": rule}
    sc.workload.orders = 150
    ev2, wh2 = run(sc, wh.wl, wh.layout)
    assert wh2.dispatching.rule == rule
    assert len(ev2) > 0


def test_ware_ops_dispatching_without_library_gives_clear_error():
    from warehousesim.integrations import ware_ops as wo
    from warehousesim.strategies import make
    if wo.library_available():
        pytest.skip("library is installed")
    with pytest.raises(ImportError, match="3.13"):
        make("dispatching", {"name": "ware_ops", "rule": "edd"})


def test_pick_list_releases_incomplete_batch_exactly_at_max_wait():
    import simpy
    from warehousesim.strategies.release import PickList

    class FakeSim:
        def __init__(self):
            self.env, self.released = simpy.Environment(), []
            self.t_end = 1e9

        def order_volume(self, o):
            return 1.0

        def order_aisles(self, o):
            return set()

        def release_batch(self, orders):
            self.released.append((self.env.now, [o["id"] for o in orders]))

    sim, pl = FakeSim(), PickList(batch_size=3, max_wait_min=10)

    def arrivals():
        for i, t in enumerate((0.0, 120.0)):
            yield sim.env.timeout(t - sim.env.now)
            pl.on_arrival(sim, dict(id=i, due=1e9, lines=[]))

    sim.env.process(arrivals())
    sim.env.run(until=3000)
    assert sim.released == [(600.0, [0, 1])]               # exactly arrival + 10 min, no polling delay
    assert pl._armed is None


def test_walker_only_serves_production_orders_with_walkers_via_gitterboxen(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    arrived = ev[ev.event == "order_arrived"]
    prod = arrived[arrived["info"].str.contains("kind=production")]
    cust = arrived[arrived["info"].str.contains("kind=customer")]
    assert len(prod) > 0 and len(cust) > 0                              # both kinds are generated and kept
    ends = ev[ev.event == "task_end"]
    delivered = ends[ends["info"] == "deliver"]
    assert len(delivered) > 0
    assert set(delivered.worker.str[:6]) <= {w.id[:6] for w in wh.workers if w.role == "picker"}   # walkers, no forklift
    assert not any(w.role == "driver" for w in wh.workers)
    shipped = set(ev[ev.event == "shipped"].order_id)
    assert set(prod.order_id) & shipped                                 # production orders reach the production
    packed = set(ev[ev.event == "packed"].order_id)
    assert not (set(prod.order_id) & packed)                            # production does not go through packing
    assert wh.gb_free <= wh.sc.gitterboxen


def test_walker_tours_use_trolley_for_heavy_and_production_else_bin(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1}, heavy_kg=2.0, trolleys=2)
    picked = ev[ev.event == "picked"]
    assert set(picked["info"].dropna()) == {"trolley", "bin"}
    arrived = ev[ev.event == "order_arrived"]
    prod_ids = set(arrived[arrived["info"].str.contains("kind=production")].order_id)
    # production: always trolley (ends in the Gitterbox); a bin tour never contains a heavy article
    assert set(picked[picked.order_id.isin(prod_ids)]["info"]) == {"trolley"}
    bins = picked[picked["info"] == "bin"]
    assert not any(wh.heavy.get(k) for k in bins.sku)
    # customer tour with a heavy article -> trolley for the whole tour
    heavy_orders = set(picked[picked.sku.map(lambda k: bool(wh.heavy.get(k)))].order_id)
    cust_heavy = picked[picked.order_id.isin(heavy_orders - prod_ids)]
    assert set(cust_heavy["info"]) == {"trolley"}
    assert wh.trolleys_free == 2                                          # all trolleys are back at the end
    assert len(set(picked[picked["info"] == "trolley"].order_id)) > 0


def test_carrier_capacity_limits_batches(tmp_path):
    tours = lambda ev: int(((ev.event == "task_end") & (ev["info"] == "pick")).sum())  # noqa: E731
    rel = {"name": "pick_list", "batch_size": 4, "max_wait_min": 20}
    big = dict(bin_volume_l=1e9, bin_kg=1e9, trolley_volume_l=1e9, trolley_kg=1e9)
    _, ev_big, _ = _walker_scenario(tmp_path, rel, **big)
    _, ev_small, wh = _walker_scenario(tmp_path, rel, bin_volume_l=20.0, bin_kg=5.0, trolley_volume_l=60.0,
                                       trolley_kg=30.0)
    assert tours(ev_small) > tours(ev_big)                               # small carriers -> more, smaller tours
    # every released multi-order tour respects its capacity
    for o in wh.batch_log if hasattr(wh, "batch_log") else []:
        assert wh.batch_fits(o)
    assert (ev_small.event == "shipped").sum() == (ev_small.event == "order_arrived").sum()


def test_batch_fits_uses_trolley_capacity_for_heavy_articles(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1}, heavy_kg=2.0)
    heavy = next(k for k, v in wh.heavy.items() if v)
    light = next(k for k, v in wh.heavy.items() if not v)
    wh.sc.bin_volume_l, wh.sc.bin_kg, wh.sc.trolley_volume_l, wh.sc.trolley_kg = 1.0, 1.0, 1e9, 1e9
    o = lambda sku: dict(id=sku, due=0.0, lines=[(sku, 1)], kind="customer")      # noqa: E731
    assert wh.batch_fits([o(heavy), o(light)])                           # heavy -> trolley capacity
    assert not wh.batch_fits([o(light), o(light)])                       # light only -> tiny bin
    assert wh.batch_fits([o(light)])                                     # a single order always goes


def test_article_handling_types_cost_time_and_default_to_direct(tmp_path):
    from warehousesim.data.synthetic import SyntheticConfig, generate
    wl = generate(SyntheticConfig(days=2, orders=50, skus=300, unpack_share=0.2, repack_share=0.1), 1)
    share = wl.skus.handling.value_counts(normalize=True)
    assert set(wl.skus.handling) == {"direct", "unpack", "repack"}
    assert 0.05 < share["repack"] < 0.2 and 0.1 < share["unpack"] < 0.3
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    h = ev[ev.event == "handling"]
    assert len(h) > 0 and set(h["info"]) <= {"unpack", "repack"}
    assert all(wh.handling[k] == t for k, t in zip(h.sku, h["info"]))
    base = h[h["info"] == "unpack"].duration.mean(), h[h["info"] == "repack"].duration.mean()
    assert base[1] > base[0]                                             # repacking takes longer than unpacking
    picked = ev[ev.event == "picked"]
    direct = picked[picked.sku.map(lambda k: wh.handling[k] == "direct")]
    assert len(direct) > 0 and not (set(direct.sku) & set(h.sku))        # direct articles never get handling time


def test_fixed_articles_own_one_place_chaotic_ones_never_use_it(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1}, **{"workload.fixed_share": 0.3})
    assert wh.fixed_slot and len(wh.fixed_slot) <= 0.35 * 300 + 400            # some fixed articles got a place
    owner = {s: k for k, s in wh.fixed_slot.items()}
    assert len(owner) == len(wh.fixed_slot)                                   # one place per article, no sharing
    placed = ev[ev.event.isin(["stock_init", "stored"])]
    placed = placed[placed.slot.isin(list(owner))]
    assert len(placed) > 0
    assert all(owner[int(s)] == k for s, k in zip(placed.slot, placed.sku))   # only the owner is ever stored there
    first = ev[ev.event == "stock_init"].drop_duplicates("sku").set_index("sku")
    hit = [first.slot[k] == s for k, s in wh.fixed_slot.items() if k in first.index]
    assert hit and sum(hit) / len(hit) > 0.9                                  # initial stock goes to the fixed place


def test_fixed_location_column_assigns_a_given_place_and_block_mode(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    sku = next(k for k in wh.putaway_mode)
    from warehousesim.data.synthetic import generate
    wl = generate(sc.workload, sc.seed)
    wl.skus["putaway_mode"] = "chaotic"
    target = next(n for n in wh.layout.names if n.startswith("A5_") and wh.layout.index[n] in set(wh.layout.slot_node))
    wl.skus.loc[wl.skus.sku == sku, ["putaway_mode", "fixed_location"]] = ["fixed", target]
    sc.fixed_full = "block"
    ev2, wh2 = run(sc, wl, wh.layout)
    assert wh2.fixed_slot[sku] in set(__import__("numpy").flatnonzero(wh2.layout.slot_node == wh2.layout.index[target]))
    assert (ev2.event == "fixed_slot").sum() == 1


@pytest.mark.parametrize("name", ["fill_existing", "best_fit", "balance_aisles", "nearest_to_pack", "heavy_near_pack"])
def test_new_putaway_strategies_run_and_store_everything(tmp_path, name):
    from warehousesim.api import run as run_
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    sc.strategies.putaway = name
    from warehousesim.data.synthetic import generate
    ev2, wh2 = run_(sc, generate(sc.workload, sc.seed), wh.layout)
    assert (ev2.event == "stored").sum() > 0 and (ev2.event == "putaway_blocked").sum() == 0


def test_fill_existing_adds_to_the_slot_that_already_holds_the_sku(tmp_path):
    from warehousesim.strategies import make
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    sku = next(k for k, v in wh.inv.sku_slots.items() if v)
    slot = next(iter(wh.inv.sku_slots[sku]))
    wh.inv.free[slot] = wh.layout.slot_vol[slot]                          # make sure there is room
    hu = dict(sku=sku, qty=1, volume=wh.uv[sku], src=wh.layout.IN, tier="forward")
    assert make("putaway", "fill_existing").choose(wh, hu) in wh.inv.sku_slots[sku]


def test_article_table_roundtrip_and_applied_by_the_simulation(tmp_path):
    from warehousesim.data.articles import apply_table, diff_rows, load_table, merge_skus
    from warehousesim.data.synthetic import generate
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    wl = generate(sc.workload, sc.seed)
    base = merge_skus(wl.skus, None)
    sku_a, sku_b = base.sku[0], base.sku[1]
    edited = base.copy()
    edited.loc[0, ["putaway_mode", "handling"]] = ["fixed", "repack"]
    edited.loc[1, "handling"] = "unpack"
    rows = diff_rows(base, edited)
    assert list(rows.sku) == [sku_a, sku_b]                                # only the changed articles are stored
    assert rows.loc[1, "putaway_mode"] == ""                               # unchanged cells stay empty
    path = tmp_path / "articles.csv"
    rows.to_csv(path, index=False)
    assert load_table(path) is not None
    out = merge_skus(wl.skus, path)
    assert out.loc[0, "putaway_mode"] == "fixed" and out.loc[0, "handling"] == "repack"
    assert out.loc[1, "handling"] == "unpack" and out.loc[1, "putaway_mode"] == base.loc[1, "putaway_mode"]
    assert apply_table(wl, None) is wl                                     # no file -> workload untouched
    sc.article_table = str(path)
    ev2, wh2 = run(sc, wl, wh.layout)
    assert wh2.handling[sku_a] == "repack" and wh2.handling[sku_b] == "unpack"
    assert sku_a in wh2.fixed_slot or (ev2.event == "fixed_unassigned").any()
    path.write_text("sku,handling\nSKU00000,oops\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid handling"):
        load_table(path)


def test_random_initial_stock_hits_the_fill_level_and_abc_split(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1}, initial_stock="random",
                                  initial_fill=0.4, initial_abc_share={"A": 0.6, "B": 0.3, "C": 0.1})
    r = wh.initial_report
    assert r["mode"] == "random" and abs(r["fill_slots"] - 0.4) < 0.02            # share of occupied compartments
    assert 0.0 < r["fill_volume"] < r["fill_slots"] + 1e-9                         # partly filled compartments
    init = ev[ev.event == "stock_init"]
    cls = init.sku.map(wh.abc).value_counts(normalize=True)
    assert cls["A"] > cls["B"] > cls["C"]                                          # 60 / 30 / 10 split
    assert abs(cls["A"] - 0.6) < 0.05
    assert init.slot.is_unique                                                     # one SKU (one stock row) per compartment
    sc2, ev2, wh2 = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1}, initial_stock="random",
                                     initial_fill=0.4, initial_abc_share={"A": 0.6, "B": 0.3, "C": 0.1})
    assert ev[ev.event == "stock_init"].sku.tolist() == ev2[ev2.event == "stock_init"].sku.tolist()   # reproducible


def test_initial_stock_file_is_checked_and_placed(tmp_path):
    from warehousesim.data.initial_fill import check_rows, location_table, read_file
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    lay, sk = wh.layout, wh.wl.skus
    locs = location_table(lay)
    a, b, c = locs.location[0], locs.location[1], locs.location[2]
    sku1, sku2 = sk.sku[0], sk.sku[1]
    uv = float(sk.unit_volume[0])
    fits = int(locs.volume_l[0] // uv)
    f = tmp_path / "init.csv"
    f.write_text("\n".join(["location,sku,qty",
                            f"{a},{sku1},{max(1, fits)}",             # ok
                            f"{b},{sku1},{fits + 1000}",              # too many units for the volume
                            f"{b},NOPE,1",                            # unknown SKU
                            f"NOWHERE,{sku2},1",                      # unknown location
                            f"{c},{sku2},0",                          # qty must be positive
                            f"{a},{sku2},1"]), encoding="utf-8")      # compartment a already holds sku1
    ok, issues = check_rows(read_file(f), lay, sk)
    assert list(ok.location) == [a] and len(issues) == 5
    text = " | ".join(issues.problem)
    assert "does not fit by volume" in text and "unknown SKU" in text and "unknown location" in text
    assert "positive" in text and "one SKU per compartment" in text
    sc.initial_stock, sc.initial_stock_file = "file", str(f)
    from warehousesim.data.synthetic import generate
    ev2, wh2 = run(sc, generate(sc.workload, sc.seed), lay)
    init = ev2[ev2.event == "stock_init"]
    assert len(init) == 1 and init.sku.iloc[0] == sku1 and int(init.slot.iloc[0]) == int(locs.slot[0])
    assert wh2.initial_report["mode"] == "file" and wh2.initial_report["occupied"] == 1
    assert len(wh2.initial_report["issues"]) == 5


def test_initial_abc_share_must_add_up_to_100_percent():
    from pydantic import ValidationError
    Scenario(initial_abc_share={"A": 0.5, "B": 0.3, "C": 0.2})
    Scenario(initial_abc_share={"A": 1 / 3, "B": 1 / 3, "C": 1 / 3})
    for bad in ({"A": 0.5, "B": 0.3, "C": 0.3}, {"A": 0.5, "B": 0.3}, {"A": 1.2, "B": -0.2, "C": 0.0},
                {"A": 0.5, "B": 0.3, "X": 0.2}):
        with pytest.raises(ValidationError, match="initial_abc_share"):
            Scenario(initial_abc_share=bad)


def test_detailed_view_compartments_do_not_overlap_and_are_filled_by_bin(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1}, initial_stock="random")
    fig = warehouse_figure(Replay(ev, wh.layout), [3600.0, 7200.0], detailed_shelf_view=True)
    outline = next(t for t in fig.data if t.name == "Compartment outline")
    xs = np.array([np.nan if v is None else v for v in outline.x], float).reshape(-1, 6)[:, :4]
    ys = np.array([np.nan if v is None else v for v in outline.y], float).reshape(-1, 6)[:, :4]
    L, R, B, T = xs.min(1), xs.max(1), ys.min(1), ys.max(1)
    over = sum(int(((L < R[a] - 1e-6) & (R > L[a] + 1e-6) & (B < T[a] - 1e-6) & (T > B[a] + 1e-6)).sum()) - 1
               for a in range(len(L)))
    assert len(L) == int((wh.layout.slot_area == "shelf").sum()) and over == 0       # nothing lies on top of another
    names = [t.name for t in fig.data]
    assert {"empty", "1-25 % full", "75-100 %", "Sublocations", "Workers"} <= set(names)
    assert len(fig.frames) == 2 and all(len(f.data) == len(fig.frames[0].data) for f in fig.frames)


def test_comparison_statistics_pair_by_seed():
    from warehousesim.analysis.compare import paired_vs_first, summarize
    rows = []
    for seed, noise in zip(range(1, 7), (0.0, 1.0, -1.0, 2.0, -2.0, 0.5)):       # shared seed noise cancels in pairs
        rows.append({"variant": "A", "seed": seed, "km": 100 + 10 * noise})
        rows.append({"variant": "B", "seed": seed, "km": 90 + 10 * noise})
    raw = pd.DataFrame(rows)
    s = summarize(raw, ["km"])
    assert list(s.variant) == ["A", "B"] and (s.runs == 6).all() and s["km ±95%"].iloc[0] > 5
    pv = paired_vs_first(raw, "km", 0.1)
    assert abs(pv.difference.iloc[0] + 10) < 1e-9 and pv["±95%"].iloc[0] < 1e-9 and pv.clear.iloc[0] == "yes"


def test_handling_time_follows_configured_mean_and_distribution(tmp_path):
    out = {}
    for dist in ("lognormal", "normal"):
        sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1},
                                      **{"workload.unpack_share": 1.0, "workload.repack_share": 0.0})
        sc2 = sc.model_copy(deep=True)
        sc2.times.unpack_base, sc2.times.unpack_per_unit = 100.0, 0.0
        sc2.times.unpack_noise, sc2.times.unpack_dist = 0.3, dist
        ev2, _ = run(sc2)
        d = ev2[ev2.event == "handling"].duration
        assert len(d) > 50 and abs(d.mean() - 100) < 6 and 15 < d.std() < 45 and d.min() > 0
        out[dist] = d
    assert abs(out["lognormal"].skew()) > abs(out["normal"].skew())      # lognormal has the long right tail
    with pytest.raises(Exception):
        Scenario(times={"unpack_dist": "uniform"})


def test_handling_steps_fill_the_handling_time_and_show_in_the_hover(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1},
                                  **{"workload.unpack_share": 0.0, "workload.repack_share": 1.0})
    h = ev[ev.event == "handling"].iloc[0]
    st_ = ev[(ev.event == "handling_step") & (ev.worker == h.worker) & (ev.ts >= h.ts) & (ev.ts < h.ts + h.duration - 1e-6)]
    n = len(sc.times.repack_steps)
    first = st_.iloc[:n]
    assert len(first) == n and abs(first.duration.sum() - h.duration) < 1e-6
    assert abs(first.ts.iloc[0] - h.ts) < 1e-6 and abs(first.ts.iloc[-1] + first.duration.iloc[-1] - h.ts - h.duration) < 1e-6
    rp = Replay(ev, wh.layout)
    mid = first.ts.iloc[2] + first.duration.iloc[2] / 2                      # middle of the third step
    row = rp.positions(mid).set_index("worker").loc[h.worker]
    assert sc.times.repack_steps[2].name in row.activity and "step 3/5" in row.activity and "still" in row.activity
    # the split follows the step weights; one setting without steps keeps the old single wait
    sc2 = sc.model_copy(deep=True)
    sc2.times.repack_steps = []
    ev2, _ = run(sc2)
    assert not ev2["info"].astype(str).str.startswith("repack|").any() and (ev2.event == "handling").sum() > 0


def test_pick_steps_split_the_pick_time_without_changing_it(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    sc2 = sc.model_copy(deep=True)
    sc2.times.pick_steps = []
    ev2, _ = run(sc2)
    assert not ev2["info"].astype(str).str.startswith("pick|").any()
    assert (ev2.event == "picked").sum() == (ev.event == "picked").sum()          # same work, only without step events
    picks = ev[(ev.event == "handling_step") & ev["info"].str.startswith("pick|")]
    assert len(picks) >= 3 * (ev.event == "picked").sum() * 0.9
    rp = Replay(ev, wh.layout)
    r = picks.iloc[1]
    row = rp.positions(r.ts + r.duration / 2).set_index("worker").loc[r.worker]
    assert r["info"].split("|")[1] in row.activity and "pick" in row.activity


def test_playback_frames_follow_the_speed_and_step_logging_can_be_switched_off(tmp_path):
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    rp = Replay(ev, wh.layout)
    times = [8 * 3600 + i * 0.2 for i in range(50)]                          # real time: 5 pictures per second
    fig = warehouse_figure(rp, times, frame_ms=200, workers_only=True)
    assert len(fig.frames) == 50 and all(len(f.data) == 1 and f.data[0].name == "Workers" for f in fig.frames)
    assert fig.layout.updatemenus[0].buttons[0].args[1]["frame"]["duration"] == 200
    assert len(fig.layout.sliders[0].steps) <= 200
    sc2 = sc.model_copy(deep=True)
    sc2.log_steps = False
    ev2, _ = run(sc2)
    assert (ev.event == "handling_step").sum() > 0 and (ev2.event == "handling_step").sum() == 0
    for e in ("picked", "shipped", "handling"):                             # same simulation, only fewer log lines
        assert (ev.event == e).sum() == (ev2.event == e).sum()


def test_live_environment_paces_pauses_and_stops():
    import threading
    import time
    from warehousesim.sim.live import LiveEnvironment
    env = LiveEnvironment(speed=1000.0, lookahead=0.0, paused=True)
    log = []

    def proc():
        for _ in range(5):
            yield env.timeout(60)
            log.append(env.now)
    env.process(proc())
    th = threading.Thread(target=lambda: _swallow(env), daemon=True)
    th.start()
    time.sleep(0.3)
    assert env.now == 0 and not log                       # paused: nothing is computed ahead
    t0 = time.monotonic()
    env.resume()
    th.join(5)
    elapsed = time.monotonic() - t0
    assert log == [60, 120, 180, 240, 300] and 0.2 < elapsed < 2.0       # 300 s at 1000x = 0.3 s real time
    env2 = LiveEnvironment(speed=1.0, lookahead=0.0, paused=False)       # real time, then stopped from outside
    env2.process((lambda: (yield env2.timeout(1000)))())
    err = []
    th2 = threading.Thread(target=lambda: _swallow(env2, err), daemon=True)
    th2.start()
    time.sleep(0.2)
    env2.stop()
    th2.join(2)
    assert err == ["Stopped"] and 0 <= env2.view_time() < 5


def _swallow(env, err=None):
    from warehousesim.sim.live import Stopped
    try:
        env.run()
    except Stopped:
        if err is not None:
            err.append("Stopped")


def test_live_session_streams_the_same_data_as_the_recorded_player(tmp_path):
    import time
    from warehousesim.ui import live_server, player
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    rec = player.build(ev, wh.layout, wh.t_end)["chunk"]
    s = live_server.LiveSession(sc, generate(sc.workload, sc.seed), wh.layout, speed=1e9, paused=False)
    cursor, parts, t0 = 0, [], time.time()
    while time.time() - t0 < 120:
        j = s.poll(cursor)
        parts.append(j["chunk"])
        cursor = j["cursor"]
        if j["done"]:
            break
        time.sleep(0.05)
    assert j["done"] and j["error"] is None
    moves = lambda ch: sum(len(w["mv"]["ts"]) for w in ch["w"])           # noqa: E731
    assert sum(moves(c) for c in parts) == moves(rec) > 100
    assert sum(len(c["fill"]["t"]) for c in parts) == len(rec["fill"]["t"])
    assert sorted({w["id"] for c in parts for w in c["w"]}) == sorted(w["id"] for w in rec["w"])
    assert sum(len(c["paths"]) for c in parts) > 0 and "pick" in [k for c in parts for k in c["kinds"]]


def test_saved_runs_roundtrip_and_queue_saves_every_finished_run(tmp_path):
    import time
    from warehousesim import runs as store
    from warehousesim.ui import live_server
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    rd = tmp_path / "runs"
    rid = store.save_run(sc, ev, wh.t_end, "my run / 1", rd)
    assert rid.endswith("my-run-1") and (rd / rid / "master_data").is_dir() and store.list_runs(rd)[0]["id"] == rid
    got = store.load_run(rid, rd)
    assert len(got.events) == len(ev) and abs(got.kpis["lead_time_h_mean"] - kpis(ev, wh.t_end)["lead_time_h_mean"]) < 1e-9
    assert abs(kpis(got.events, got.meta["t_end"])["walked_km_total"] - kpis(ev, wh.t_end)["walked_km_total"]) < 1e-6
    assert got.scenario.model_dump() == sc.model_dump()
    store.delete_run(rid, rd)
    assert store.list_runs(rd) == []
    # a queue of three different runs: one after another, each one saved, in order
    jobs = []
    for size in (1, 2, 3):
        s2 = sc.model_copy(deep=True)
        s2.strategies.release = {"name": "pick_list", "batch_size": size, "batch_method": "fcfs"}
        jobs.append((f"batch{size}", s2))
    q = live_server.LiveQueue(jobs, speed=1e9, paused=False, save=True, runs_dir=rd)
    t0 = time.time()
    while not q.finished and time.time() - t0 < 240:
        time.sleep(0.2)
    assert q.finished and [j["status"] for j in q.status()] == ["done"] * 3
    saved = sorted(store.list_runs(rd), key=lambda m: m["created"] + m["name"])
    assert sorted(m["name"] for m in saved) == ["batch1", "batch2", "batch3"]
    assert all((rd / m["id"] / "events.parquet").exists() for m in saved)
    r1 = next(m for m in saved if m["name"] == "batch1")
    assert abs(store.load_run(r1["id"], rd).kpis["walked_km_total"] - kpis(ev, wh.t_end)["walked_km_total"]) < 1e-6


def test_player_data_covers_the_recorded_run(tmp_path):
    import json
    from warehousesim.ui import player
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    d = player.build(ev, wh.layout, wh.t_end)
    html = player.page(d)
    assert "__DATA__" not in html and "__CHUNK__" not in html and "__LIVE__" not in html and "__HEIGHT__" not in html
    json.loads(json.dumps(d))                                                # serialisable
    ch = d["chunk"]
    assert len(ch["w"]) == int((ev.event == "worker_defined").sum())
    assert sum(len(w["mv"]["ts"]) for w in ch["w"]) == int((ev.event == "move").sum())
    assert sum(len(w["sp"]["ts"]) for w in ch["w"]) == int((ev.event == "handling_step").sum())
    assert len(d["static"]["rects"]) == 4 * int((wh.layout.slot_area == "shelf").sum())


def test_every_article_type_can_have_its_own_phase_lists(tmp_path):
    from warehousesim.scenarios import HandlingStep
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1},
                                  **{"workload.unpack_share": 0.3, "workload.repack_share": 0.3})
    kinds = wh.handling
    sc2 = sc.model_copy(deep=True)
    sc2.times.repack_pick_steps = [HandlingStep(name="Grab the box", seconds=5, per_unit=1),
                                   HandlingStep(name="Carry it", seconds=15, per_unit=2)]
    sc2.times.direct_steps = [HandlingStep(name="Label the bin", seconds=3, per_unit=0.5)]        # no total given
    ev2 = run(sc2)[0]
    steps = ev2[ev2.event == "handling_step"].copy()
    steps["sku_kind"] = steps.sku.map(kinds)
    names = lambda kind, prefix: set(steps[(steps.sku_kind == kind) & steps["info"].str.startswith(prefix)]["info"].str.split("|").str[1])   # noqa: E731
    assert names("repack", "pick|") == {"Grab the box", "Carry it"}                 # own pick phases for repack articles
    assert names("unpack", "pick|") == {s.name for s in sc.times.pick_steps}        # the others keep the general ones
    assert names("direct", "direct|") == {"Label the bin"}                         # direct articles got a handling phase
    h = ev2[(ev2.event == "handling") & (ev2["info"] == "direct")]
    assert len(h) > 20 and h.duration.mean() > 2                                  # time = sum of the steps (3 s + 0.5 s/unit)
    assert (ev[ev.event == "handling"]["info"] != "direct").all()                  # unchanged without direct steps


def test_pick_time_is_the_sum_of_its_phases(tmp_path):
    from warehousesim.scenarios import HandlingStep
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    sc2 = sc.model_copy(deep=True)
    sc2.times.pick_steps = [HandlingStep(name="a", seconds=10, per_unit=0), HandlingStep(name="b", seconds=30, per_unit=0)]
    ev2 = run(sc2)[0]
    st_ = ev2[(ev2.event == "handling_step") & ev2["info"].str.startswith("pick|")]
    per_line = st_.groupby(["entity_id", "order_id", "sku"]).duration.sum()
    assert 25 < per_line.mean() < 60                       # about 40 s per line, independent of pick_base (20 s)


def test_compare_table_groups_seed_repetitions(tmp_path):
    from warehousesim import runs as store
    from warehousesim.analysis.compare import summarize
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    rd = tmp_path / "runs"
    ids = [store.save_run(sc, ev, wh.t_end, n, rd) for n in ("a (seed 1)", "a (seed 2)", "b-s1", "b-s2")]
    raw = store.compare_table(ids, rd)
    assert sorted(raw.variant.unique()) == ["a", "b"] and raw.groupby("variant").size().tolist() == [2, 2]
    assert len(summarize(raw, ["walked_km_total"])) == 2


def test_merge_stops_does_phases_once_and_shared_location_batches_by_common_place(tmp_path):
    from warehousesim.scenarios import HandlingStep
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 8, "batch_method": "shared_location",
                                             "batch_params": {"level": "sku"}},
                                  **{"workload.unpack_share": 0.3, "workload.repack_share": 0.3, "workload.skus": 12})
    n_lines = int((ev.event == "picked").sum())
    sc2 = sc.model_copy(deep=True)
    sc2.merge_stops = True
    ev2 = run(sc2)[0]
    assert (ev2.event == "picked").sum() > 0
    first = lambda e: e[(e.event == "handling_step") & e["info"].str.startswith("pick|Find")]       # noqa: E731
    assert len(first(ev2)) < len(first(ev))                                  # 'find the compartment' only once per stop
    assert len(first(ev)) == n_lines                                         # without the switch: once per line
    assert ev2[ev2.event == "walk"].shape[0] <= ev[ev.event == "walk"].shape[0] if "walk" in set(ev.event) else True
    # the open phase of a carton is skipped for the 2nd line of a stop, the close phase for the 1st
    s = HandlingStep(name="x", seconds=1, scope="first"), HandlingStep(name="y", seconds=1, scope="last"), HandlingStep(name="z", seconds=1)
    from warehousesim.sim.engine import Warehouse
    assert [h.name for h in Warehouse._scoped(s, (0, 2))] == ["x", "z"] and [h.name for h in Warehouse._scoped(s, (1, 2))] == ["y", "z"]
    assert [h.name for h in Warehouse._scoped(s, (0, 1))] == ["x", "y", "z"]
    # the new batching method accepts the levels and rejects others
    from warehousesim.strategies.release import PickList
    for lv in PickList.LEVELS:
        PickList(batch_size=3, batch_method="shared_location", batch_params={"level": lv})
    with pytest.raises(ValueError):
        PickList(batch_size=3, batch_method="shared_location", batch_params={"level": "color"})


def test_packing_phases_in_walker_mode(tmp_path):
    from warehousesim.scenarios import HandlingStep
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    sc2 = sc.model_copy(deep=True)
    sc2.pack_by_steps = True
    sc2.times.pack_steps = [HandlingStep(name="Walk to pack", seconds=0, walk_to="PACK"), HandlingStep(name="Label", seconds=20, per_unit=5),
                            HandlingStep(name="Seal", seconds=10), HandlingStep(name="To outbound", seconds=5, walk_to="OUT")]
    ev2 = run(sc2)[0]
    p = ev2[(ev2.event == "handling_step") & ev2["info"].str.startswith("pack|")]
    n_packed = int((ev2.event == "packed").sum())
    assert n_packed > 20 and len(p) == 4 * n_packed                                  # four phases per order
    assert set(p["info"].str.split("|").str[1]) == {"Walk to pack", "Label", "Seal", "To outbound"}
    sc3 = sc.model_copy(deep=True)
    sc3.pack_by_steps = False
    ev3 = run(sc3)[0]
    assert ev3["info"].astype(str).str.startswith("pack|").sum() == 0                  # off = as before
    lab = p[p["info"].str.contains("Label")]
    assert lab.duration.mean() > 25                                                  # 20 s + 5 s per line
    assert (ev2.event == "shipped").sum() > 0


def test_player_workers_carry_role_and_shift(tmp_path):
    from warehousesim.ui import player
    sc, ev, wh = _walker_scenario(tmp_path, {"name": "pick_list", "batch_size": 1})
    ws = player.build(ev, wh.layout, wh.t_end)["chunk"]["w"]
    roles = {w["role"] for w in ws}
    assert {"picker", "receiver"} <= roles
    assert all(w["shift"] in ([6.0, 14.0], [14.0, 22.0]) for w in ws if w["role"] in ("picker", "receiver"))


# ------------------------------------------------------------------ pallet rack (rows 13 / 14)
def _pallet_scenario(storage="rack_only", replen="on_empty", **layout):
    sc = Scenario.from_yaml("scenarios/plan.yaml")
    sc.layout.pallet_rows = 2
    for k_, v_ in layout.items():
        setattr(sc.layout, k_, v_)
    sc.forklifts = 1
    sc.workload.days, sc.workload.orders, sc.workload.skus = 3, 400, 120
    sc.initial_stock, sc.initial_fill = "random", 0.5
    sc.strategies.storage, sc.strategies.replenishment = storage, replen
    return sc


def test_pallet_rows_layout():
    lay = Layout(_pallet_scenario().layout)
    pal = np.flatnonzero(lay.slot_area == "pallet")
    assert len(pal) == 2 * 22 * 5 and lay.has_pallets and lay.plan_location_map_loaded
    assert lay.slot_reserve[pal].all() and not lay.slot_hazmat[pal].any()
    assert sorted(set(lay.slot_level[pal])) == [1, 2, 3, 4, 5]
    assert {lay.names[lay.slot_node[s]][:3] for s in pal} == {"A13", "A14"}
    assert lay.slot_sublocation_names[int(pal[0])] == f"{lay.names[lay.slot_node[pal[0]]]}-1"
    # own walking axis W7 and the forklift station at the top, all connected
    assert lay.FK is not None and lay.index["W7_1"] in range(len(lay.names))
    assert np.isfinite(lay.D[lay.IN, lay.index["A14_22"]]) and lay.D[lay.IN, lay.FK] > 0
    # the rows lie LEFT of the existing shelf columns (smaller x in the plan)
    assert lay.visual_xy[lay.index["A13_1"]][0] < lay.visual_xy[lay.index["A12_1"]][0]
    assert lay.visual_xy[lay.index["A14_1"]][0] < lay.visual_xy[lay.index["A13_1"]][0]
    assert not Layout(Scenario.from_yaml("scenarios/plan.yaml").layout).has_pallets


def test_pallet_rows_need_walker_only():
    sc = _pallet_scenario()
    sc.walker_only = False
    with pytest.raises(ValueError):
        Warehouse(sc, generate(sc.workload, sc.seed))


@pytest.mark.parametrize("storage,replen", [("rack_only", "on_empty"), ("overflow", "min_fill"), ("abc", "scan"),
                                           ("share", "abc_days"), ("pallet_size", "random"), ("fixed", "min_days"),
                                           ("cover", "min_days"), ("shelf_only", "none")])
def test_pallet_rack_strategies_run(storage, replen):
    sc = _pallet_scenario(storage, replen)
    ev, wh = run(sc, generate(sc.workload, sc.seed))
    lay = wh.layout
    held = {slot: [s for s, d in wh.inv.sku_slots.items() if slot in d] for slot in wh.inv.slot_sku}
    assert all(len(v) <= 1 for v in held.values())                        # one article per place, rack included
    assert (wh.inv.free >= -1e-6).all() and (wh.inv.free <= lay.slot_vol + 1e-6).all()
    pal_stock = [s for s in held if lay.slot_area[s] == "pallet"]
    if storage == "shelf_only":
        assert not pal_stock and not (ev.event == "rack_pick").any()
    else:
        assert pal_stock
    # forklift tasks exist only when pallets are moved; walkers (receivers) do them
    rec = ev[(ev.event == "task_start") & (ev["info"] == "putaway")]
    assert rec.worker.str.startswith("receiver").all()


def test_pickers_take_cartons_from_the_rack_and_receivers_replenish():
    sc = _pallet_scenario("rack_only", "on_empty")
    ev, wh = run(sc, generate(sc.workload, sc.seed))
    rp = ev[ev.event == "rack_pick"]
    assert len(rp) and rp.worker.str.startswith("picker").all() and rp["info"].str.startswith("level").all()
    assert (ev.event == "replenished").sum() > 0
    rep = ev[(ev.event == "task_start") & (ev["info"] == "replenish")]
    assert rep.worker.str.startswith("receiver").all()
    visited_fk = set(ev[ev.event == "move"].node_to) | set(ev[ev.event == "move"].node)
    assert "FK" in visited_fk                                             # the forklift is fetched from its station
    sc2 = _pallet_scenario("rack_only", "on_empty")
    sc2.pick_from_rack = False
    ev2, _ = run(sc2, generate(sc2.workload, sc2.seed))
    assert not (ev2.event == "rack_pick").any()


def test_player_data_with_pallet_rack():
    from warehousesim.ui.player import PlayerBuilder
    sc = _pallet_scenario("rack_only", "on_empty")
    ev, wh = run(sc, generate(sc.workload, sc.seed))
    pb = PlayerBuilder(wh.layout)
    static = pb.static(100.0)
    assert any(z["n"] == "FK" for z in static["zones"]) and len(static["slotRect"]) == wh.layout.n_slots
    assert all(r >= 0 for s, r in enumerate(static["slotRect"]) if wh.layout.slot_area[s] == "pallet")
    assert pb.chunk(ev)["w"]


def test_plan_pallets_scenario_file_loads_and_runs():
    sc = Scenario.from_yaml("scenarios/plan_pallets.yaml")
    assert sc.layout.pallet_rows == 8 and sc.walker_only and sc.strategies.storage == "fixed_place"
    sc.workload.days, sc.workload.orders, sc.workload.skus = 3, 300, 120
    ev, wh = run(sc, generate(sc.workload, sc.seed))
    assert (ev.event == "stored").any() and wh.layout.has_pallets


def test_eight_pallet_rows_four_aisles():
    from warehousesim.model.layout import Layout
    sc = Scenario.from_yaml("scenarios/plan_pallets.yaml")
    L = Layout(sc.layout)
    assert (L.slot_area == "pallet").sum() == 8 * 22 * 5 and L.plan_location_map_loaded
    for r in range(13, 21):
        assert f"A{r}_1" in L.index and f"A{r}_22" in L.index
    assert all(f"W{a}_1" in L.index for a in (7, 8, 9, 10))
    assert L.D[L.index["FK"], L.index["A20_22"]] < 1e6


def _truck_sc(**ib):
    sc = Scenario.from_yaml("scenarios/plan_pallets.yaml")
    sc.workload.days, sc.workload.orders, sc.workload.skus = 3, 300, 120
    sc.inbound.trucks = True
    for k, v in ib.items():
        setattr(sc.inbound, k, v)
    return sc


def test_trucks_are_unloaded_pallet_by_pallet():
    from warehousesim.data.trucks import build_trucks
    sc = _truck_sc(buffer_pallets=2)
    wl = generate(sc.workload, sc.seed)
    ev, wh = run(sc, wl)
    plan = build_trucks(sc, wl, dict(zip(wl.skus.sku, wl.skus.unit_volume)))
    assert len(plan) > 0
    assert (ev.event == "truck_arrived").sum() == (ev.event == "truck_departed").sum() == len(plan)
    assert (ev.event == "pallet_unloaded").sum() == sum(len(t["pallets"]) for t in plan)
    assert wh.inbound_buf.level == 0                          # every pallet left the inbound area again
    st_ = ev[(ev.event == "handling_step") & ev["info"].str.startswith("unload|", na=False)]
    assert len(st_) > 0 and ev.event.eq("rack_full").sum() >= 0
    assert (ev.event == "depalletized").sum() > 0
    assert ev[(ev.event == "handling_step") & ev["info"].str.startswith("depal|", na=False)].shape[0] > 0


def test_small_inbound_area_makes_trucks_wait_and_off_means_no_trucks():
    ev, _ = run(*(lambda sc: (sc, generate(sc.workload, sc.seed)))(_truck_sc(buffer_pallets=1)))
    assert (ev.event == "truck_arrived").sum() == (ev.event == "truck_departed").sum() > 0
    sc = _truck_sc()
    sc.inbound.trucks = False
    ev2, _ = run(sc, generate(sc.workload, sc.seed))
    assert not ev2.event.isin(["truck_arrived", "pallet_unloaded"]).any() and (ev2.event == "stored").any()


def test_truck_list_and_file_sources():
    from warehousesim.scenarios import Truck, TruckLine
    sc = _truck_sc(source="list", truck_list=[Truck(id="X1", day=0, hour=8, lines=[TruckLine(sku="SKU00001", pallets=2),
                                                                                    TruckLine(sku="SKU00002", pallets=1, units_per_pallet=30)])])
    ev, _ = run(sc, generate(sc.workload, sc.seed))
    assert (ev.event == "pallet_unloaded").sum() == 3
    sc = _truck_sc(source="list", truck_list=[Truck(id="X", lines=[TruckLine(sku="NOPE")])])
    with pytest.raises(ValueError, match="unknown articles"):
        run(sc, generate(sc.workload, sc.seed))
    sc = _truck_sc(source="file", truck_file="scenarios/trucks_dummy.csv")
    ev, _ = run(sc, generate(sc.workload, sc.seed))
    assert (ev.event == "truck_departed").sum() > 0


def test_player_data_with_trucks():
    sc = _truck_sc()
    ev, wh = run(sc, generate(sc.workload, sc.seed))
    from warehousesim.ui.player import PlayerBuilder
    pb = PlayerBuilder(wh.layout)
    assert pb.chunk(ev.head(4000))["w"]


def test_fixed_place_storage_strategy():
    sc = _pallet_scenario("fixed_place", "min_fill")
    wl = generate(sc.workload, sc.seed)
    ev, wh = run(sc, wl)
    fx = set(k for k, v in wh.putaway_mode.items() if v == "fixed")
    assert fx and wh.fixed_slot
    st_ = ev[ev.event == "stored"].dropna(subset=["sku"])
    rack_skus = {sk for sk, sl in zip(st_.sku, st_.slot) if wh.layout.slot_area[int(sl)] == "pallet"}
    assert rack_skus and any(k not in wh.fixed_slot for k in rack_skus)      # articles without a fixed place go to the rack
    assert (ev.event == "depalletized").sum() > 0


def test_fixed_place_split_depalletizes_what_fits_and_racks_the_rest():
    sc = _pallet_scenario("fixed_place_split", "min_fill")
    wl = generate(sc.workload, sc.seed)
    ev, wh = run(sc, wl)
    keys = ev[ev.event == "depalletized"]["info"].dropna().astype(str)
    assert keys.str.endswith(".s").sum() > 0                      # split deliveries: the Shelf part
    assert (ev.event == "stored").sum() > 0
    ev2, _ = run(_pallet_scenario("fixed_place", "min_fill"), wl)
    assert not ev2[ev2.event == "depalletized"]["info"].dropna().astype(str).str.endswith(".s").any()


def test_flowchart_spec_shows_every_decision_and_the_time_phases():
    from warehousesim.ui.flowchart import flow_html, flow_spec
    ch = {"storage": ["fixed_place"], "putaway": ["nearest"], "replenishment": ["min_fill"], "routing": ["s_shape"], "dispatching": ["fifo"]}
    for sc in (Scenario.from_yaml("scenarios/plan_pallets.yaml"), Scenario.from_yaml("scenarios/plan.yaml")):
        spec = flow_spec(sc, ch, ["fcfs size 1"], 1)
        ids = {c["id"] for c in spec["cards"]}
        assert {"storage", "putaway", "replen", "release", "routing", "dispatch", "depal", "pick", "pack"} <= ids
        assert all(a["a"] in ids and a["b"] in ids for a in spec["arrows"])
        assert next(c for c in spec["cards"] if c["id"] == "depal")["lines"]          # the phases are listed
        assert "SPEC" in flow_html(spec)
    on, off = flow_spec(Scenario.from_yaml("scenarios/plan_pallets.yaml"), ch, [], 1), flow_spec(Scenario.from_yaml("scenarios/plan.yaml"), ch, [], 1)
    assert "unload" in {c["id"] for c in on["cards"]} and "unload" not in {c["id"] for c in off["cards"]}
    assert next(c for c in off["cards"] if c["id"] == "storage")["dim"] and not next(c for c in on["cards"] if c["id"] == "storage")["dim"]


def test_deadline_classes_and_order_panel_data():
    from warehousesim.data.synthetic import SyntheticConfig, generate
    base = generate(SyntheticConfig(days=3, orders=300, skus=200), seed=3)
    cfg = SyntheticConfig(days=3, orders=300, skus=200, urgent_share=0.3, relaxed_share=0.3, relaxed_days=2)
    wl = generate(cfg, seed=3)
    o = wl.orders[wl.orders.kind == "customer"].groupby("order_id").agg(ts=("ts", "first"), due=("due_ts", "first"))
    b = base.orders.groupby("order_id").agg(due=("due_ts", "first"))
    diff = (o.due - b.due.reindex(o.index)).round()
    assert (diff == 2 * 86400).sum() > 20                      # relaxed orders: two days later
    assert (o.due >= o.ts).all()
    # off by default: unchanged data
    assert SyntheticConfig().urgent_share == 0 and SyntheticConfig().relaxed_share == 0


def test_player_chunk_has_order_life_cycle_with_picker():
    sc = _truck_sc()
    sc.workload.urgent_share = 0.3
    ev, wh = run(sc, generate(sc.workload, sc.seed))
    from warehousesim.ui.player import PlayerBuilder
    o = PlayerBuilder(wh.layout).chunk(ev)["ord"]
    assert o["a"] and o["r"] and o["p"] and o["k"] and o["q"]
    assert all(len(a) == 5 and a[2] >= a[1] - 1 and a[4] and a[4][0][1] >= 1 for a in o["a"])
    assert o["p"][0][2]  # worker id of the picker
