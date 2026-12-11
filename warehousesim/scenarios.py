"""Scenario = everything needed to reproduce a run (besides the workload data)."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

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


class HandlingStep(BaseModel):
    """One step of a handling process (shown when hovering over the worker in the 2D view)."""
    model_config = ConfigDict(extra="forbid")
    name: str
    seconds: float = 0.0              # per order line
    per_unit: float = 0.0             # per unit
    # with 'merge_stops' (several lines at the same shelf place in one stop): line = every line, first = only for the
    # first line of the stop (e.g. open the bag), last = only for the last line (e.g. close the bag)
    scope: Literal["line", "first", "last"] = "line"
    walk_to: str = ""                 # packing phases: node the worker walks to before this phase (e.g. PACK, OUT, RET; "" = stays)


def _steps(*rows) -> list[HandlingStep]:
    return [HandlingStep(name=r[0], seconds=r[1], per_unit=r[2], **({"scope": r[3]} if len(r) > 3 else {})) for r in rows]


def _unpack_steps() -> list[HandlingStep]:      # sums: 25 s per line + 4 s per unit
    return _steps(("Open the carton", 10, 1, "first"), ("Take the articles out", 10, 2), ("Close the carton, put it back", 5, 1, "last"))


def _repack_steps() -> list[HandlingStep]:      # sums: 40 s per line + 10 s per unit
    return _steps(("Open the carton, take the articles out", 8, 1, "first"), ("Fetch a new bag / packaging", 8, 1),
                  ("Pack the articles into the bag", 8, 4), ("Print and stick the new label", 10, 2),
                  ("Check, put the bag into the tote", 6, 2))


def _pack_steps() -> list[HandlingStep]:        # per order: 135 s + 12 s per order line
    return [HandlingStep(name=n, seconds=s, per_unit=u, walk_to=w) for n, s, u, w in (
        ("Walk to the pack station", 0, 0, "PACK"), ("Fetch a shipping carton", 12, 0, ""),
        ("Check the picked articles against the order", 10, 4, ""), ("Pack the articles into the carton", 15, 5, ""),
        ("Add filler / protection material", 10, 0, ""), ("Print the shipping label", 8, 0, ""),
        ("Stick the label on the carton", 8, 0, ""), ("Print and add the delivery note", 12, 3, ""),
        ("Close and seal the carton", 15, 0, ""), ("Weigh it and book it as packed", 10, 0, ""),
        ("Put the carton on the outbound pallet", 15, 0, "OUT"))]


def _depal_steps() -> list[HandlingStep]:       # sums: 60 s per pallet + 4 s per unit (= depal_base / depal_per_unit)
    return _steps(("Cut and remove the stretch film", 15, 0), ("Remove the top cover and the strapping", 10, 0),
                  ("Lift the cartons off the pallet", 15, 2), ("Scan the cartons / check the labels", 10, 1),
                  ("Put the cartons on the trolley", 10, 1))


def _unload_steps() -> list[HandlingStep]:      # truck unloading: seconds per pallet; first / last = once per truck
    return _steps(("Open the truck, check the load securing", 90, 0, "first"), ("Lift the pallet off the truck with the forklift", 25, 0),
                  ("Drive to the inbound area", 10, 0), ("Put the pallet down at the inbound area", 10, 0),
                  ("Scan the pallet label (goods receipt)", 12, 0), ("Hand over the delivery note, close the truck", 45, 0, "last"))


def _pick_steps() -> list[HandlingStep]:        # sums: 20 s per line + 3 s per unit (= pick_base / pick_per_unit)
    return _steps(("Find the compartment, check the label", 8, 0, "first"), ("Take the article(s) from the shelf", 6, 2),
                  ("Scan the article", 4, 0), ("Put it into the bin / trolley", 2, 1))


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
    unpack_base: float = 25.0         # article "unpack": take it out of the carton (label is on): per line
    unpack_per_unit: float = 4.0      # ... per unit
    repack_base: float = 40.0         # article "repack": take out of the carton, repack and relabel: per line
    repack_per_unit: float = 10.0     # ... per unit
    pack_steps: list[HandlingStep] = Field(default_factory=_pack_steps)       # packing phases (seconds per order + per order line)
    pick_steps: list[HandlingStep] = Field(default_factory=_pick_steps)       # split of the pick time at the shelf (weights)
    unpack_steps: list[HandlingStep] = Field(default_factory=_unpack_steps)   # split of the unpack time (weights)
    repack_steps: list[HandlingStep] = Field(default_factory=_repack_steps)
    # optional own phase lists per article type (None = use pick_steps); direct articles may get extra handling steps
    direct_pick_steps: list[HandlingStep] | None = None
    unpack_pick_steps: list[HandlingStep] | None = None
    repack_pick_steps: list[HandlingStep] | None = None
    direct_steps: list[HandlingStep] = Field(default_factory=list)            # empty = direct articles are just taken
    direct_base: float = 0.0
    direct_per_unit: float = 0.0
    direct_noise: float = 0.2
    direct_dist: Literal["lognormal", "normal"] = "lognormal"
    unpack_noise: float = 0.2         # spread of the unpack time (relative; sigma of the lognormal, or sd/mean if normal)
    repack_noise: float = 0.2
    unpack_dist: Literal["lognormal", "normal"] = "lognormal"   # normal is cut off at 10 % of the mean
    repack_dist: Literal["lognormal", "normal"] = "lognormal"
    depal_base: float = 60.0          # depalletizing one pallet: set-up
    depal_per_unit: float = 4.0       # ... per unit
    depal_steps: list[HandlingStep] = Field(default_factory=_depal_steps)     # depalletizing phases (seconds per pallet + per unit)
    unload_steps: list[HandlingStep] = Field(default_factory=_unload_steps)   # truck unloading phases (seconds per pallet; first/last = per truck)
    shelf_store: float = 25.0         # storing one chunk on a Shelf (manual)
    deliver_handover: float = 120.0   # handing Gitterboxen over to the production
    pack_oversize: float = 90.0       # extra packing/strapping time per oversize line
    rack_pick_base: float = 15.0      # picking cartons from a pallet in the rack: extra per stop (take the carton down)
    rack_pick_level_s: float = 12.0   # ... extra per level above the floor (ladder / platform)
    rack_replen_s: float = 20.0       # replenishment: open the pallet and take the cartons
    noise: float = 0.2


class StrategySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")   # typos in YAML must fail loudly
    putaway: str | dict = "nearest"
    dispatching: str | dict = "nearest"
    release: str | dict = "immediate"
    replenishment: str | dict = "min_days"
    storage: str | dict = "shelf_only"      # pallet rack: Shelf or rack at inbound (only with layout.pallet_rows > 0)
    routing: str | dict = "nearest_neighbor"


class TruckLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str
    pallets: int = 1
    units_per_pallet: int = 0        # 0 = a full pallet (workload.max_hu_volume)


class Truck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    day: int = 0
    hour: float = 8.0
    lines: list[TruckLine] = []


class InboundConfig(BaseModel):
    """Goods receipt by truck: the truck docks at a gate, a receiver unloads it with the forklift pallet by pallet and puts
    every pallet down in the inbound area (IN); from there it is depalletized to the Shelf or driven into the pallet rack."""
    model_config = ConfigDict(extra="forbid")
    trucks: bool = False             # False = the deliveries simply appear at IN (old behaviour)
    source: Literal["deliveries", "list", "file"] = "deliveries"   # deliveries = the generated deliveries are grouped into trucks (dummy)
    trucks_per_day: int = 3          # deliveries: trucks per delivery day
    hours: list[float] = [7.0, 10.0, 13.0]   # deliveries: arrival hour of the 1st, 2nd, ... truck of a day
    truck_list: list[Truck] = []     # list: trucks with their pallets
    truck_file: str = ""             # file: CSV truck_id, day, hour, sku, pallets, units_per_pallet
    buffer_pallets: int = 30         # pallets that fit into the inbound area at the same time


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
    walker_only: bool = False               # only walkers: inbound walkers store at the shelf, outbound walkers pick;
                                            # no forklifts, no Racking/oversize, no packing step
    docks: int = 2                          # gates for trucks (inbound.trucks) / unloading places
    inbound: InboundConfig = Field(default_factory=InboundConfig)
    pack_stations: int = 3
    aisle_capacity: int = 2                 # workers allowed in one aisle at a time (0 = unlimited)
    forklifts: int = 3
    pick_from_rack: bool = True             # pallet rack: pickers may take single cartons from rack pallets (else only the Shelf is picked)
    forklift_speed: float = 2.5
    trolleys: int = 3                       # trolleys for team picks of heavy parts (walker-only: for trolley tours)
    bin_volume_l: float = 60.0              # walker-only: capacity of a bin tour (litres, kg); limits the batch
    bin_kg: float = 25.0
    trolley_volume_l: float = 400.0         # walker-only: capacity of a trolley tour
    trolley_kg: float = 150.0
    gitterboxen: int = 40                   # wire-mesh boxes for production orders
    gb_volume: float = 1200.0               # litres per Gitterbox
    initial_stock: str = "demand"           # initial shelf filling: demand (stock table) | file | random
    initial_stock_file: str = ""            # file: CSV location, sku, qty - one row per compartment (data/initial_fill.py)
    initial_fill: float = 0.5               # random: share of shelf compartments that hold a SKU at the start
    initial_abc_share: dict[str, float] = Field(default_factory=lambda: {"A": 0.5, "B": 0.3, "C": 0.2})
                                            # random: how the occupied compartments split over the ABC classes
    initial_slot_fill_min: float = 0.3      # random: each occupied compartment is filled to a random level in [this, 1]

    @field_validator("initial_abc_share")
    @classmethod
    def _abc_share_sums_to_one(cls, v: dict[str, float]) -> dict[str, float]:
        if set(v) - {"A", "B", "C"} or any(x < 0 for x in v.values()):
            raise ValueError("initial_abc_share: keys A, B, C with values >= 0")
        if abs(sum(v.values()) - 1.0) > 1e-6:
            raise ValueError(f"initial_abc_share must add up to 1 (100 %), got {sum(v.values()):g}")
        return v
    article_table: str = ""                 # CSV with hand-edited article settings (data/articles.py); "" = none
    pack_by_steps: bool = False             # packing as the list of phases times.pack_steps (walker-only: the picker packs after the drop)
    merge_stops: bool = False               # lines of one tour at the same shelf place are done in ONE stop (phases with scope first/last only once)
    log_steps: bool = True                  # log every handling/pick step (hover text in the 2D view); False = ~30 % fewer events
    fixed_full: str = "chaotic"             # a fixed article whose place is full: chaotic (any other free place) | block
    trolley_speed_factor: float = 1.0       # walker-only: walking speed with a trolley relative to walking with a bin (1 = same)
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

    def with_walker_staffing(self, pickers: int, receivers: int) -> "Scenario":
        """Copy with early/late crews of outbound walkers (pick) and inbound walkers (store at the shelf) only."""
        sc = self.model_copy(deep=True)
        sc.workers = [
            WorkerGroup(role="picker", count=pickers, skills=["pick", "deliver", "return_check"], shift=(6, 14)),
            WorkerGroup(role="picker", count=pickers, skills=["pick", "deliver", "return_check"], shift=(14, 22)),
            WorkerGroup(role="receiver", count=receivers, skills=["depalletize", "putaway_shelf"], start="IN", shift=(6, 14)),
            WorkerGroup(role="receiver", count=receivers, skills=["depalletize", "putaway_shelf"], start="IN", shift=(14, 22)),
        ]
        return sc

    @classmethod
    def from_yaml(cls, path: str | Path) -> "Scenario":
        """Load a scenario file. `extends: other.yaml` (relative to the file) inherits everything from
        another file; the keys given here are deep-merged on top."""
        return cls.model_validate(load_yaml_dict(path))
