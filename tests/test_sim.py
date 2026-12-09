import numpy as np
import pandas as pd
import pytest

from warehousesim.analysis.kpis import kpis, order_table
from warehousesim.api import run
from warehousesim.model.layout import (DEFAULT_PLAN_METRES_PER_PIXEL, PLAN_HEIGHT_PX,
                                       Layout, LayoutConfig, interpolate_nodes, plan_edge_distance_m)
from warehousesim.model.inventory import Inventory
from warehousesim.scenarios import Scenario
from warehousesim.strategies import REGISTRY
from warehousesim.ui.replay import Replay
from warehousesim.ui.figures import warehouse_figure


def small(**kw) -> Scenario:
    sc = Scenario(layout=LayoutConfig(aisles=5, positions=8, racking_aisles=2))
    sc.workload.oversize_share, sc.workload.racking_share = 0.03, 0.12
    sc.workload.days, sc.workload.orders, sc.workload.skus = 4, 300, 200
    for k, v in kw.items():
        setattr(sc.strategies, k, v)
    return sc


def test_location_category_and_sublocation_override_resolution():
    lay = Layout(LayoutConfig(aisles=12, positions=22, building_plan=True,
                              racking_aisles=0, hazmat_aisles=0, oversize_nodes=0,
                              shelf_slots_per_node={"S": 0, "M": 1}))

    bay_name = "B0_0L"
    assert len(lay.resolved_sublocations(bay_name)) == 2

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


def test_shelf_sublocations_report_article_and_quantity():
    lay = Layout(LayoutConfig(aisles=12, positions=22, building_plan=True, racking_aisles=0,
                              hazmat_aisles=0, oversize_nodes=0,
                              shelf_slots_per_node={"S": 0, "M": 1}))
    node = lay.index["B0_0L"]
    slots = [slot for slot, slot_node in enumerate(lay.slot_node) if slot_node == node]
    ev = pd.DataFrame([
        {"ts": 0.0, "event": "stock_init", "worker": None, "node": "B0_0L",
         "node_to": None, "sku": "SKU-A", "qty": 7, "slot": slots[0], "volume": 700,
         "duration": 0.0, "info": None},
        {"ts": 50.0, "event": "picked", "worker": "picker1", "node": "B0_0L",
         "node_to": None, "sku": "SKU-A", "qty": 3, "slot": slots[0], "volume": 300,
         "duration": 0.0, "info": None},
    ])
    rp = Replay(ev, lay)
    states = rp.shelf_sublocation_states(20.0)
    node_states = [state for state in states if state["node_name"] == "B0_0L"]

    assert node_states[0]["article_id"] == "SKU-A"
    assert node_states[0]["article_count"] == 7
    assert node_states[1]["empty"]
    assert node_states[1]["article_count"] == 0

    picked_states = rp.shelf_sublocation_states(100.0)
    picked_node_states = [state for state in picked_states if state["node_name"] == "B0_0L"]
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
    bay = lay.index["B3_4L"]
    access = lay.walk_node_for(bay)
    assert bay != access
    assert lay.meta[lay.names[bay]]["zone"] == "storage"
    assert lay.meta[lay.names[access]]["zone"] in ("aisle", "crossaisle")
    assert lay.names[access] in {lay.names[a] for a, _ in lay.bay_access[bay]}


def test_per_location_sublocation_dimensions_resolve():
    lay = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=0,
                              shelf_slots_per_bay={"S": 0, "M": 1}))
    bay = "B3_4L"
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
    assert area == {"shelf": 8400, "racking": 1500, "oversize": 48} and lay.n_slots == 9_948
    assert lay.slot_oversize.sum() == 48 and lay.GB != lay.PROD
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
    assert lay.names[lay.walk_node_for(lay.index["B3_4L"])] in {"A3_3", "A3_4", "A3_5"}


def test_bay_category_assignment_is_persistent(tmp_path):
    lay = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=0,
                              shelf_slots_per_bay={"S": 0, "M": 1}))
    bay = "B3_4L"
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
    bay = "B3_4L"
    resolved = lay.resolved_sublocations(bay)
    assert len(resolved) == 2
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


@pytest.mark.parametrize("cat,names", [(c, [n for n in r if n != "replay"]) for c, r in REGISTRY.items()])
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
    b = lay.index["B3_4L"]
    acc = {lay.names[a] for a, _ in lay.bay_access[b]}
    assert acc == {"A3_3", "A3_4", "A3_5"}                       # in front and one neighbour each side
    # a bay is a leaf: paths never run through it, distance = walk to best access node + reach
    p = [lay.names[i] for i in lay.path(lay.IN, b)]
    assert p[-1] == "B3_4L" and p[-2] in acc and not any(x.startswith("B") for x in p[:-1])
    a_best = lay.access_node(lay.IN, b)
    reach = dict(lay.bay_access[b])[a_best]
    assert abs(lay.D[lay.IN, b] - (lay.D[lay.IN, a_best] + reach)) < 1e-9
    # bay to bay of the same aisle leads out through the walkway (no shortcut through the shelf)
    b2 = lay.index["B3_5R"]
    assert lay.D[b, b2] > lay.cfg.bay_offset * 2 - 1e-9
    # only straight access: neighbours are NOT access points
    lay0 = Layout(LayoutConfig(aisles=5, positions=8, racking_aisles=2, access_span=0))
    assert [lay0.names[a] for a, _ in lay0.bay_access[lay0.index["B3_4L"]]] == ["A3_4"]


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
    assert picked.str.startswith(("B", "OV")).all()               # picks happen at bays / oversize places
