"""CLI: python -m warehousesim run scenarios/baseline.yaml --out runs/baseline"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .analysis.kpis import kpis
from .api import run
from .scenarios import Scenario


def sweep_cmd(a):
    import yaml

    from .experiments.runner import summarize, sweep
    spec = yaml.safe_load(Path(a.spec).read_text())
    base = Scenario.from_yaml(spec["base"])
    for k, v in (spec.get("override") or {}).items():
        obj = base
        *par, leaf = k.split(".")
        for p in par:
            obj = getattr(obj, p)
        setattr(obj, leaf, v)
    grid = spec["grid"]
    df = sweep(base, grid, seeds=spec.get("seeds", [1]))
    keys = list(grid)
    summ = summarize(df, keys)
    import pandas as pd
    pd.set_option("display.width", 220, "display.max_columns", 30)
    print(summ.round(3).to_string(index=False))
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        df.to_csv(out / "runs.csv", index=False)
        summ.to_csv(out / "summary.csv", index=False)


def main():
    ap = argparse.ArgumentParser(prog="warehousesim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("scenario")
    r.add_argument("--out", default=None)
    r.add_argument("--days", type=int)
    r.add_argument("--orders", type=int)
    w = sub.add_parser("sweep", help="grid of settings x seeds, results with confidence intervals")
    w.add_argument("spec", help="YAML: base: <scenario.yaml>, grid: {dotted.path: [values]}, seeds: [..]")
    w.add_argument("--out", default=None)
    a = ap.parse_args()
    if a.cmd == "sweep":
        return sweep_cmd(a)
    sc = Scenario.from_yaml(a.scenario)
    if a.days:
        sc.workload.days = a.days
    if a.orders:
        sc.workload.orders = a.orders
    t = time.time()
    ev, wh = run(sc)
    print(f"{len(ev)} events in {time.time()-t:.1f}s")
    k = kpis(ev, wh.t_end)
    print(json.dumps(k, indent=2))
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        wh.log.to_parquet(out / "events.parquet")
        (out / "kpis.json").write_text(json.dumps(k, indent=2))
        (out / "scenario.json").write_text(sc.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
