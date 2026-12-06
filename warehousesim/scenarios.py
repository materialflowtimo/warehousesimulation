"""Scenario = everything needed to reproduce a run (besides the workload data)."""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from .data.synthetic import SyntheticConfig
from .model.layout import LayoutConfig


class WorkerGroup(BaseModel):
    role: str
    count: int
    skills: list[str]
    speed: float = 1.2        # m/s walking
    start: str = "PACK"       # node name
    shift: tuple[float, float] = (6.0, 22.0)   # on duty from/to (hour of day)


class Times(BaseModel):
    """Mean handling times in seconds (lognormal noise sigma=noise)."""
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
    pack_oversize: float = 90.0       # extra packing/strapping time per oversize line
    noise: float = 0.2


class StrategySpec(BaseModel):
    putaway: str | dict = "nearest"
    dispatching: str | dict = "nearest"
    release: str | dict = "immediate"
    replenishment: str | dict = "min_days"
    routing: str | dict = "nearest_neighbor"


class Disruptions(BaseModel):
    forklift_mtbf_h: float = 0.0     # mean time between forklift breakdowns (0 = off); 1 forklift down at a time
    forklift_mttr_h: float = 2.0     # mean repair time
    absence_prob: float = 0.0        # probability that a worker is absent on a given day
    surge_day: int = -1              # day with extra orders (-1 = off)
    surge_factor: float = 1.0        # 2.0 = twice the orders on that day


class Scenario(BaseModel):
    name: str = "baseline"
    seed: int = 1
    drain_days: int = 2                     # run on after last arrival to finish work
    layout: LayoutConfig = Field(default_factory=LayoutConfig)
    workload: SyntheticConfig = Field(default_factory=SyntheticConfig)
    docks: int = 2
    pack_stations: int = 3
    aisle_capacity: int = 2                 # workers allowed in one aisle at a time (0 = unlimited)
    forklifts: int = 3
    forklift_speed: float = 2.5
    pallet_volume: float = 400.0            # HUs above this need a forklift
    return_restock_prob: float = 0.7
    times: Times = Field(default_factory=Times)
    workers: list[WorkerGroup] = [
        WorkerGroup(role="picker", count=3, skills=["pick", "return_check"], shift=(6, 14)),
        WorkerGroup(role="picker", count=3, skills=["pick", "return_check"], shift=(14, 22)),
        WorkerGroup(role="driver", count=1, skills=["putaway"], start="IN", shift=(6, 14)),
        WorkerGroup(role="driver", count=1, skills=["putaway"], start="IN", shift=(14, 22)),
        WorkerGroup(role="packer", count=2, skills=["pack"], shift=(6, 14)),
        WorkerGroup(role="packer", count=1, skills=["pack"], shift=(14, 22)),
    ]
    strategies: StrategySpec = Field(default_factory=StrategySpec)
    disruptions: Disruptions = Field(default_factory=Disruptions)

    def with_staffing(self, pickers: int, drivers: int, packers: int) -> "Scenario":
        """Copy with the standard early/late shift crews of the given size (per shift)."""
        sc = self.model_copy(deep=True)
        sc.workers = [
            WorkerGroup(role="picker", count=pickers, skills=["pick", "return_check"], shift=(6, 14)),
            WorkerGroup(role="picker", count=pickers, skills=["pick", "return_check"], shift=(14, 22)),
            WorkerGroup(role="driver", count=drivers, skills=["putaway", "replenish"], start="IN", shift=(6, 14)),
            WorkerGroup(role="driver", count=drivers, skills=["putaway", "replenish"], start="IN", shift=(14, 22)),
            WorkerGroup(role="packer", count=packers, skills=["pack"], shift=(6, 14)),
            WorkerGroup(role="packer", count=packers, skills=["pack"], shift=(14, 22)),
        ]
        return sc

    @classmethod
    def from_yaml(cls, path: str | Path) -> "Scenario":
        return cls.model_validate(yaml.safe_load(Path(path).read_text()))
