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


def real_cmd(a):
    import pandas as pd

    from .analysis.validation import validate
    from .data.calibration import calibrate_times
    from .data.wms import import_wms, scenario_for
    pd.set_option("display.width", 200)
    wl, real, rep = import_wms(a.folder)
    print(rep)
    sc = Scenario.from_yaml(a.scenario)
    if a.staffing:
        sc = sc.with_staffing(*map(int, a.staffing.split(",")))
    if a.release:
        sc.strategies.release = a.release
    sc = scenario_for(wl, sc)
    ev, wh = run(sc, wl)
    v = validate(real, ev)
    print("\n== model with default times ==\n", v.summary.round(3).to_string(index=False), "\npassed:", v.passed)
    if a.calibrate and real.tasks is not None:
        sc.times, hist = calibrate_times(sc, wl, real.tasks)
        ev, wh = run(sc, wl)
        v = validate(real, ev)
        print("\n== after calibration ==\n", v.summary.round(3).to_string(index=False), "\npassed:", v.passed)
        print(sc.times.model_dump_json(indent=1))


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
    sub.add_parser("dump", help="print the default scenario as commented YAML")
    rl = sub.add_parser("real", help="import WMS CSVs, replay them in the model, validate (optionally calibrate)")
    rl.add_argument("folder")
    rl.add_argument("--scenario", default="scenarios/baseline.yaml")
    rl.add_argument("--calibrate", action="store_true")
    rl.add_argument("--staffing", default=None, help="pickers,drivers,packers per shift, e.g. 3,1,2")
    rl.add_argument("--release", default=None, help="release strategy name, e.g. batch")
    a = ap.parse_args()
    if a.cmd == "dump":
        from .config import dump_yaml
        print(dump_yaml(Scenario()), end="")
        return
    if a.cmd == "real":
        return real_cmd(a)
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
