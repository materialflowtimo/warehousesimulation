"""High-level helpers: run a scenario and get the event log."""
from __future__ import annotations

import pandas as pd

from .data.synthetic import Workload, generate
from .model.layout import Layout
from .scenarios import Scenario
from .sim.engine import Warehouse


def run(sc: Scenario, wl: Workload | None = None, layout: Layout | None = None) -> tuple[pd.DataFrame, Warehouse]:
    wl = wl or generate(sc.workload, sc.seed)
    wh = Warehouse(sc, wl, layout)
    wh.run()
    return wh.log.to_dataframe(), wh
