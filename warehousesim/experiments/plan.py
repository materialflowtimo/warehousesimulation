"""Experiment plans: a table (CSV / TXT / Excel) with one row per run and one column per parameter.

Columns
  run            name of the run (optional; default "run1", "run2", ...)
  replications   number of replications; seeds = base seed, base seed+1, ... (optional, default 1)
  seeds          explicit seeds, e.g. "1,2,3" (instead of replications)
  base           scenario file from scenarios/ to start from, e.g. "quick" (optional)
  staffing       crew per shift "pickers/drivers/packers[/receivers]", e.g. "3/2/2" or "3/2/2/1"
  anything else  a dotted scenario parameter, e.g. strategies.putaway, layout.aisles, workload.orders,
                 times.pick_base, disruptions.surge_factor, forklifts, seed ... (see scenarios/baseline.yaml)
Strategy parameters: batch(max_orders=3, interval_min=20). Lists/dicts as YAML: [6, 14]. Empty cell = keep base.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from ..scenarios import Scenario, merge_dicts
from ..strategies import make
from .runner import DEFAULT_METRICS, _one, summarize

SPECIAL = {"run", "replications", "seeds", "base", "staffing"}
STRATEGY_CATS = ["putaway", "dispatching", "release", "routing", "replenishment"]


@dataclass
class Run:
    name: str
    scenario: Scenario
    seeds: list[int]
    params: dict = field(default_factory=dict)
    row: int = 0


# ------------------------------------------------------------------ reading
def read_plan(source, filename: str | None = None) -> pd.DataFrame:
    """source: path or file-like object (Streamlit upload). Excel: first sheet. Text: delimiter detected
    (comma, semicolon, tab); decimal commas ("0,5") in text cells are accepted."""
    name = (filename or getattr(source, "name", str(source))).lower()
    if name.endswith((".xlsx", ".xlsm", ".xls")):
        df = pd.read_excel(source, sheet_name=0, dtype=object)
    else:
        raw = source.read() if hasattr(source, "read") else Path(source).read_bytes()
        text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
        first = text.splitlines()[0] if text.strip() else ""
        sep = max([",", ";", "\t"], key=first.count)
        df = pd.read_csv(io.StringIO(text), sep=sep, dtype=object, skipinitialspace=True)
    df = df.dropna(how="all")
    df.columns = [str(c).strip() for c in df.columns]
    df = df.loc[:, [c for c in df.columns if not c.startswith("Unnamed") and c and not c.startswith("#")]]
    return df.reset_index(drop=True)


def _num(v: str):
    if re.fullmatch(r"-?\d+,\d+", v):
        return float(v.replace(",", "."))
    return None


def parse_cell(col: str, v):
    """Cell -> python value (None for empty)."""
    if v is None or (isinstance(v, float) and np.isnan(v)) or (isinstance(v, str) and not v.strip()):
        return None
    if hasattr(v, "item") and not isinstance(v, str):
        v = v.item()
    if not isinstance(v, str):
        return v
    v = v.strip()
    if col.startswith("strategies."):
        m = re.fullmatch(r"([A-Za-z_]+)\s*\((.*)\)", v)
        if m:
            d = {"name": m.group(1)}
            for part in filter(None, (x.strip() for x in m.group(2).split(","))):
                k, _, val = part.partition("=")
                d[k.strip()] = yaml.safe_load(val.strip())
            return d
        return v
    n = _num(v)
    if n is not None:
        return n
    try:
        return yaml.safe_load(v)
    except yaml.YAMLError:
        return v


def _nest(path: str, value) -> dict:
    d: dict = value
    for k in reversed(path.split(".")):
        d = {k: d}
    return d


# ------------------------------------------------------------------ building runs
def build_runs(plan: pd.DataFrame, base: Scenario, scenario_dir: Path | None = None) -> tuple[list[Run], list[str]]:
    from ..config import SCENARIO_DIR
    scenario_dir = scenario_dir or SCENARIO_DIR
    runs, errors = [], []
    for i, row in plan.iterrows():
        line = i + 2                                                  # row number as seen in Excel
        name = parse_cell("run", row.get("run")) or f"run{i + 1}"
        try:
            sc = base
            b = parse_cell("base", row.get("base"))
            if b:
                p = scenario_dir / f"{b}.yaml"
                if not p.exists():
                    raise ValueError(f"unknown base scenario '{b}' (have {[f.stem for f in scenario_dir.glob('*.yaml')]})")
                sc = Scenario.from_yaml(p)
            over: dict = {}
            params = {}
            for col in plan.columns:
                if col in SPECIAL:
                    continue
                v = parse_cell(col, row[col])
                if v is None:
                    continue
                over = merge_dicts(over, _nest(col, v))
                params[col] = v if isinstance(v, (str, int, float, bool)) else str(v)
            sc = Scenario.model_validate(merge_dicts(sc.model_dump(mode="json"), over))   # unknown keys raise
            st = parse_cell("staffing", row.get("staffing"))
            if st is not None:
                crew = [int(x) for x in re.split(r"[/\-;:, ]+", str(st).strip()) if x]
                if len(crew) not in (3, 4):
                    raise ValueError(f"staffing must be 'pickers/drivers/packers[/receivers]', got '{st}'")
                sc = sc.with_staffing(*crew)
                params["staffing"] = "/".join(map(str, crew))
            for cat in STRATEGY_CATS:                                  # unknown strategy names / parameters
                make(cat, getattr(sc.strategies, cat))
            seeds = parse_cell("seeds", row.get("seeds"))
            if seeds is not None:
                seeds = [int(x) for x in re.split(r"[;,\s]+", str(seeds).strip()) if x]
            else:
                n = int(parse_cell("replications", row.get("replications")) or 1)
                seeds = [sc.seed + k for k in range(n)]
            runs.append(Run(str(name), sc, seeds, params, line))
        except Exception as e:                                         # collect all problems, report together
            msg = str(e).splitlines()[0] if not hasattr(e, "errors") else "; ".join(
                f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
            errors.append(f"Row {line} ({name}): {msg}")
    dup = [n for n in {r.name for r in runs} if sum(r.name == n for r in runs) > 1]
    if dup:
        errors.append(f"duplicate run names: {dup}")
    return runs, errors


# ------------------------------------------------------------------ executing
def execute(runs: list[Run], progress=None, processes: int = 1) -> pd.DataFrame:
    """One row per (run, seed). Sequential by default (processes=1)."""
    jobs = [(r.scenario.model_dump_json(), seed, {"run": r.name, **r.params}) for r in runs for seed in r.seeds]
    rows = []
    if processes <= 1:
        for k, j in enumerate(jobs):
            if progress:
                progress(k / len(jobs), f"{j[2]['run']} (Seed {j[1]})")
            rows.append(_one(j))
    else:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(processes) as ex:
            for k, r in enumerate(ex.map(_one, jobs)):
                rows.append(r)
                if progress:
                    progress((k + 1) / len(jobs), f"{r['run']} (Seed {r['seed']})")
    if progress:
        progress(1.0, "done")
    return pd.DataFrame(rows)


def summarize_runs(df: pd.DataFrame, runs: list[Run]) -> pd.DataFrame:
    """Mean (and 95 % CI when replicated) per run, in plan order."""
    t = summarize(df, ["run"], [m for m in DEFAULT_METRICS + ["lines_short", "oversize_picks", "orders_shipped"] if m in df])
    par = pd.DataFrame([{"run": r.name, **r.params} for r in runs])
    return par.merge(t, on="run", how="right").set_index("run").loc[[r.name for r in runs]].reset_index()


def results_xlsx(plan: pd.DataFrame, summary: pd.DataFrame, per_run: pd.DataFrame) -> bytes:
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as w:
        summary.to_excel(w, sheet_name="Summary", index=False)
        per_run.to_excel(w, sheet_name="Runs", index=False)
        plan.to_excel(w, sheet_name="Plan", index=False)
    return bio.getvalue()


# ------------------------------------------------------------------ template
TEMPLATE = pd.DataFrame([
    dict(run="base", replications=3),
    dict(run="random", replications=3, **{"strategies.putaway": "random"}),
    dict(run="abc", replications=3, **{"strategies.putaway": "abc"}),
    dict(run="batching", replications=3, **{"strategies.release": "batch(max_orders=4, interval_min=15)"}),
    dict(run="low_staff", replications=3, staffing="2/1/1"),
    dict(run="surge", replications=3, **{"disruptions.surge_day": 8, "disruptions.surge_factor": 2.0}),
])
HELP = pd.DataFrame({"Column": ["run", "replications", "seeds", "base", "staffing", "strategies.<kind>",
                                "<path.to.parameter>", "(empty)"],
                     "Meaning": [
    "Name of the run", "Number of replications (seeds counting up from the base seed)",
    "alternatively explicit seeds, e.g. 1,2,3",
    "Scenario file from scenarios/ as starting point, e.g. quick",
    "Staff per shift: pickers/drivers/packers[/receivers], e.g. 3/2/2 or 3/2/2/1",
    "putaway | dispatching | release | routing | replenishment; with parameters: batch(max_orders=3, interval_min=20)",
    "any parameter from scenarios/baseline.yaml, e.g. layout.aisles, workload.orders, times.pick_base, forklifts",
    "empty cell = the base value is kept"]})


def template_files() -> tuple[str, bytes]:
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as w:
        TEMPLATE.to_excel(w, sheet_name="Plan", index=False)
        HELP.to_excel(w, sheet_name="Help", index=False)
    return TEMPLATE.to_csv(index=False), bio.getvalue()
