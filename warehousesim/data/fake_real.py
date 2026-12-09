"""'Reality' stand-in until real data exists: simulate a hidden warehouse whose parameters differ from
our model defaults, then export it in WMS format. Lets us test import -> replay -> validate -> calibrate."""
from __future__ import annotations

from pathlib import Path

from ..api import run
from ..data.synthetic import SyntheticConfig, generate
from ..model.layout import LayoutConfig
from ..scenarios import Scenario
from .wms import export_wms


def hidden_reality(days=14, orders=4700) -> Scenario:
    sc = Scenario(seed=99, layout=LayoutConfig(), workload=SyntheticConfig(days=days, orders=orders, skus=2000))
    sc = sc.with_staffing(3, 1, 2)
    t = sc.times
    t.pick_base, t.pick_per_unit, t.pack_base, t.putaway_store = 30.0, 4.5, 70.0, 45.0   # slower than the model
    sc.strategies.release = {"name": "batch", "interval_min": 20, "max_orders": 3}
    return sc


def make(folder: str | Path, days=14, orders=4700) -> Scenario:
    sc = hidden_reality(days, orders)
    wl = generate(sc.workload, sc.seed)
    ev, _ = run(sc, wl)
    export_wms(ev, wl, folder)
    return sc


if __name__ == "__main__":
    import sys
    make(sys.argv[1] if len(sys.argv) > 1 else "examples/fake_real")
