"""Scenario = everything needed to reproduce a run (besides the workload data)."""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .data.synthetic import SyntheticConfig
from .model.layout import LayoutConfig


def merge_dicts(base: dict, over: dict) -> dict:
    """Deep merge: dicts are merged key by key, everything else (incl. lists) is replaced."""
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = merge_dicts(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_yaml_dict(path: str | Path) -> dict:
    path = Path(path)
    d = yaml.safe_load(path.read_text()) or {}
    parent = d.pop("extends", None)
    return merge_dicts(load_yaml_dict(path.parent / parent), d) if parent else d


def _baseline_layout() -> LayoutConfig:
    return LayoutConfig(aisles=10, positions=25, racking_aisles=3,
                        racking_slots_per_bay=10,
                        shelf_slots_per_bay={"S": 14, "M": 10},
                        bay_sides=2, bay_offset=1.2, access_span=0,
                        hazmat_aisles=1, oversize_nodes=8)


def _baseline_workload() -> SyntheticConfig:
    return SyntheticConfig(oversize_share=0.03, racking_share=0.12)


class WorkerGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")   # typos in YAML must fail loudly
    role: str
    count: int
    skills: list[str]
    speed: float = 1.2        # m/s walking
    start: str = "PACK"       # node name
    shift: tuple[float, float] = (6.0, 22.0)   # on duty from/to (hour of day)


class Times(BaseModel):
    """Mean handling times in seconds (lognormal noise sigma=noise)."""
    model_config = ConfigDict(extra="forbid")   # typos in YAML must fail loudly
    unload_hu: float = 90.0
    putaway_pickup: float = 40.0
    putaway_store: float = 30.0
    pick_base: float = 20.0
    pick_per_unit: float = 3.0
    pack_base: float = 45.0
    pack_per_line: float = 15.0
    pack_drop: float = 15.0
    return_inspect: float = 120.0
    pick_oversize: float = 60.0       # handling per unit, oversize (forklift)
    pick_racking_base: float = 40.0   # forklift picking from a Racking position: per stop
    pick_racking_per_unit: float = 10.0
    pick_heavy_per_unit: float = 25.0  # two people lift one heavy unit onto the trolley
    depal_base: float = 60.0          # depalletizing one pallet: set-up
    depal_per_unit: float = 4.0       # ... per unit
    shelf_store: float = 25.0         # storing one chunk on a Shelf (manual)
    deliver_handover: float = 120.0   # handing Gitterboxen over to the production
    pack_oversize: float = 90.0       # extra packing/strapping time per oversize line
    noise: float = 0.2


class StrategySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")   # typos in YAML must fail loudly
    putaway: str | dict = "nearest"
    dispatching: str | dict = "nearest"
    release: str | dict = "immediate"
    replenishment: str | dict = "min_days"
    routing: str | dict = "nearest_neighbor"


class Disruptions(BaseModel):
    model_config = ConfigDict(extra="forbid")   # typos in YAML must fail loudly
    forklift_mtbf_h: float = 0.0     # mean time between forklift breakdowns (0 = off); 1 forklift down at a time
    forklift_mttr_h: float = 2.0     # mean repair time
    absence_prob: float = 0.0        # probability that a worker is absent on a given day
    surge_day: int = -1              # day with extra orders (-1 = off)
    surge_factor: float = 1.0        # 2.0 = twice the orders on that day


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")   # typos in YAML must fail loudly
    name: str = "baseline"
    seed: int = 1
    drain_days: int = 2                     # run on after last arrival to finish work
    layout: LayoutConfig = Field(default_factory=_baseline_layout)
    workload: SyntheticConfig = Field(default_factory=_baseline_workload)
    docks: int = 2
    pack_stations: int = 3
    aisle_capacity: int = 2                 # workers allowed in one aisle at a time (0 = unlimited)
    forklifts: int = 3
    forklift_speed: float = 2.5
    trolleys: int = 3                       # trolleys for team picks of heavy parts
    gitterboxen: int = 40                   # wire-mesh boxes for production orders
    gb_volume: float = 1200.0               # litres per Gitterbox
    heavy_kg: float = 20.0                  # units at least this heavy are picked by two people with a trolley
    shelf_chunk_volume: float = 400.0       # depalletized goods are moved to the Shelf in chunks of this size
    forward_cover_days: float = 14.0        # depalletize a delivery while the Shelf holds < this many days of demand; else pallet -> Racking
    return_restock_prob: float = 0.7
    times: Times = Field(default_factory=Times)
    workers: list[WorkerGroup] = [
        WorkerGroup(role="picker", count=3, skills=["pick", "return_check"], shift=(6, 14)),
        WorkerGroup(role="picker", count=3, skills=["pick", "return_check"], shift=(14, 22)),
        WorkerGroup(role="driver", count=2, skills=["putaway"], start="IN", shift=(6, 14)),
        WorkerGroup(role="driver", count=2, skills=["putaway"], start="IN", shift=(14, 22)),
        WorkerGroup(role="packer", count=2, skills=["pack"], shift=(6, 14)),
        WorkerGroup(role="packer", count=1, skills=["pack"], shift=(14, 22)),
        WorkerGroup(role="receiver", count=1, skills=["depalletize", "putaway_shelf"], start="IN", shift=(6, 14)),
        WorkerGroup(role="receiver", count=1, skills=["depalletize", "putaway_shelf"], start="IN", shift=(14, 22)),
    ]
    strategies: StrategySpec = Field(default_factory=StrategySpec)
    disruptions: Disruptions = Field(default_factory=Disruptions)

    def with_staffing(self, pickers: int, drivers: int, packers: int, receivers: int = 1) -> "Scenario":
        """Copy with the standard early/late shift crews of the given size (per shift)."""
        sc = self.model_copy(deep=True)
        sc.workers = [
            WorkerGroup(role="picker", count=pickers, skills=["pick", "return_check"], shift=(6, 14)),
            WorkerGroup(role="picker", count=pickers, skills=["pick", "return_check"], shift=(14, 22)),
            WorkerGroup(role="driver", count=drivers, skills=["putaway", "replenish"], start="IN", shift=(6, 14)),
            WorkerGroup(role="driver", count=drivers, skills=["putaway", "replenish"], start="IN", shift=(14, 22)),
            WorkerGroup(role="packer", count=packers, skills=["pack"], shift=(6, 14)),
            WorkerGroup(role="packer", count=packers, skills=["pack"], shift=(14, 22)),
            WorkerGroup(role="receiver", count=receivers, skills=["depalletize", "putaway_shelf"], start="IN", shift=(6, 14)),
            WorkerGroup(role="receiver", count=receivers, skills=["depalletize", "putaway_shelf"], start="IN", shift=(14, 22)),
        ]
        return sc

    @classmethod
    def from_yaml(cls, path: str | Path) -> "Scenario":
        """Load a scenario file. `extends: other.yaml` (relative to the file) inherits everything from
        another file; the keys given here are deep-merged on top."""
        return cls.model_validate(load_yaml_dict(path))
