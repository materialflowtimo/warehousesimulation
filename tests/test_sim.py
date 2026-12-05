import numpy as np
import pandas as pd
import pytest

from warehousesim.analysis.kpis import kpis, order_table
from warehousesim.api import run
from warehousesim.model.layout import Layout, LayoutConfig
from warehousesim.scenarios import Scenario
from warehousesim.strategies import REGISTRY


def small(**kw) -> Scenario:
    sc = Scenario(layout=LayoutConfig(aisles=4, positions=8))
    sc.workload.days, sc.workload.orders, sc.workload.skus = 4, 300, 200
    for k, v in kw.items():
        setattr(sc.strategies, k, v)
    return sc


def test_layout_connected_and_sized():
    lay = Layout(LayoutConfig())
    assert lay.n_slots == 10_000
    assert np.isfinite(lay.D).all()
    assert lay.dist(lay.IN, lay.PACK) > 0
    p = lay.path(lay.IN, lay.RET)
    assert p[0] == lay.IN and p[-1] == lay.RET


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
    assert (ot.arrived <= ot.released).all() and (ot.released <= ot.packed).all()
    assert (ot.packed <= ot.shipped).all()
    # stock conservation: initial + stored - picked == final stock
    q = lambda e: ev[ev.event == e].qty.sum()  # noqa: E731
    final = sum(sum(d.values()) for d in inv.sku_slots.values())
    assert final == q("stock_init") + q("stored") - q("picked")


@pytest.mark.parametrize("cat,names", [(c, list(r)) for c, r in REGISTRY.items()])
def test_every_strategy_runs(cat, names):
    for n in names:
        spec = {"name": n, "interval_min": 30} if n == "wave" else n
        ev, wh = run(small(**{cat: spec}))
        assert kpis(ev, wh.t_end)["orders_shipped"] > 250
