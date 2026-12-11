"""Saved simulation runs: one folder per run in runs/ (settings, event log, KPIs and a copy of the master data used).

    save_run(sc, ev, t_end, name)  -> run id          list_runs() -> newest first        load_run(id) -> Loaded
    delete_run(id)
"""
from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from .analysis.kpis import kpis
from .config import dump_yaml
from .scenarios import Scenario

ROOT = Path(__file__).resolve().parents[1]
RUNS_DIR = ROOT / "runs"
ASSETS = ROOT / "assets"
_MASTER_DATA = ("shelf_locations.json", "article_table.csv", "initial_stock.csv")
_STRING_COLS = ("entity_id", "order_id", "info")


@dataclass
class Loaded:
    meta: dict
    scenario: Scenario
    events: pd.DataFrame
    kpis: dict


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text.strip()).strip("-")[:60] or "run"


def _clean(v):
    if isinstance(v, (np.floating, float)):
        return None if v != v else float(v)
    if isinstance(v, np.integer):
        return int(v)
    return v


def save_run(sc: Scenario, ev: pd.DataFrame, t_end: float, name: str, runs_dir: Path | None = None) -> str:
    runs_dir = Path(runs_dir or RUNS_DIR)
    created = datetime.now()
    rid = f"{created:%Y%m%d-%H%M%S}_{_slug(name)}"
    folder, n = runs_dir / rid, 2
    while folder.exists():
        folder, rid, n = runs_dir / f"{rid}-{n}", f"{rid}-{n}", n + 1
    folder.mkdir(parents=True)
    (folder / "scenario.yaml").write_text(dump_yaml(sc), encoding="utf-8")
    df = ev.copy()
    for c in _STRING_COLS:
        df[c] = df[c].astype("string")
    df.to_parquet(folder / "events.parquet")
    k = {a: _clean(b) for a, b in kpis(ev, t_end).items()}
    (folder / "kpis.json").write_text(json.dumps(k, indent=1), encoding="utf-8")
    st = sc.strategies
    meta = {"id": rid, "name": name, "created": created.isoformat(timespec="seconds"), "t_end": float(t_end),
            "events": int(len(ev)), "days": sc.workload.days, "orders": sc.workload.orders, "skus": sc.workload.skus,
            "seed": sc.seed, "putaway": st.putaway if isinstance(st.putaway, str) else st.putaway.get("name"),
            "release": st.release if isinstance(st.release, str) else json.dumps(st.release, sort_keys=True),
            "dispatching": st.dispatching if isinstance(st.dispatching, str) else st.dispatching.get("name"),
            "on_time_rate": k.get("on_time_rate"), "lead_time_h_mean": k.get("lead_time_h_mean")}
    (folder / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    snap = folder / "master_data"
    snap.mkdir()
    for f in _MASTER_DATA:                                  # so the run can be reproduced after the data changed
        if (ASSETS / f).exists():
            shutil.copy2(ASSETS / f, snap / f)
    return rid


def list_runs(runs_dir: Path | None = None) -> list[dict]:
    out = []
    for f in sorted(Path(runs_dir or RUNS_DIR).glob("*/meta.json"), reverse=True):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            continue
    return sorted(out, key=lambda m: m.get("created", ""), reverse=True)


def load_run(rid: str, runs_dir: Path | None = None) -> Loaded:
    folder = Path(runs_dir or RUNS_DIR) / rid
    ev = pd.read_parquet(folder / "events.parquet")
    for c in _STRING_COLS:
        ev[c] = ev[c].astype(object).where(ev[c].notna(), None)
    return Loaded(json.loads((folder / "meta.json").read_text(encoding="utf-8")),
                  Scenario.from_yaml(folder / "scenario.yaml"), ev,
                  json.loads((folder / "kpis.json").read_text(encoding="utf-8")))


def compare_table(ids: list[str], runs_dir: Path | None = None) -> pd.DataFrame:
    """KPIs of saved runs, one row per run (events are not loaded). The variant is the run name without a seed suffix, so
    repetitions of one variant (' (seed 2)', '-s2') end up in the same group."""
    rows = []
    for rid in ids:
        folder = Path(runs_dir or RUNS_DIR) / rid
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        k = json.loads((folder / "kpis.json").read_text(encoding="utf-8"))
        variant = re.sub(r"(\s*\(seed \d+\)|-s\d+)$", "", meta["name"])
        rows.append({"variant": variant, "seed": meta["seed"], "run": rid, **k})
    return pd.DataFrame(rows)


def delete_run(rid: str, runs_dir: Path | None = None) -> None:
    folder = Path(runs_dir or RUNS_DIR) / rid
    if folder.parent.resolve() == Path(runs_dir or RUNS_DIR).resolve() and folder.exists():
        shutil.rmtree(folder)
