# Warehouse Simulation – Overall Plan

Status: Draft v0.1 – for joint review. None of this is set in stone.

## 1. Goals

1. **Model a warehouse**: goods receiving, putaway, (manual) storage with many articles of different sizes, retrieval/picking, packing area, shipping, returns.
2. **Generic & changeable**: layout, processes, resources and strategies are configuration/plugins, not hard-wired.
3. **Compare strategies**: putaway (slotting), dispatching (who does which task), scheduling (order release, waves, batches), warehouse operations (replenishment, relocation) – interchangeable and testable under identical conditions.
4. **Observe**: user interface with live/replay view and KPIs.
5. **Real data**: import real data so the simulation can "replay" it and be compared with reality (validation) or calibrated from it.

Non-goals (for now): 3D visualization, real-time connection to a production WMS, optimization solvers (will come later as a strategy plugin).

## 2. Technology decisions

| Topic | Proposal | Rationale |
|---|---|---|
| Language | Python ≥ 3.11 | requested; large ecosystem for data |
| Simulation core | **SimPy** (process-based discrete-event simulation) | Note: you wrote "SymPy" – that is computer algebra and not intended for DES. I am assuming **SimPy** is meant. |
| Models/config | pydantic + YAML | validated, versionable scenarios |
| Event store | Parquet (DuckDB for querying) or SQLite | the event log is the central interface |
| Backend/API | FastAPI + WebSocket | control the simulation, stream events |
| Frontend | Web (TypeScript + Canvas/PixiJS for the layout, simple charts for KPIs) | observe in the browser, no desktop install |
| Tests | pytest + hypothesis | check determinism & invariants |
| Tooling | uv, ruff, mypy | |

Early option: phase 1 UI in **Streamlit/Plotly** instead of a custom frontend if something visible is wanted quickly; the event log concept makes switching later cheap.

## 3. Guiding principles

- **Event log as single source of truth.** The simulation writes *only* a structured event log (who/what/where/when/state transition). UI, KPIs, replay and comparison with real data all read the same format. Real data is translated into the same format → simulation and reality are directly comparable.
- **Separation of mechanics ↔ policy.** The model describes *what is possible* (paths, times, capacities); strategies decide *what is done*. Strategies are classes behind narrow interfaces.
- **Deterministic & reproducible.** One seed + one scenario file → identical result. Separate RNG streams per source of randomness (common random numbers for fair strategy comparisons).
- **Data instead of code.** Layout, article master data, resources, times, demand in configuration files.
- **Incremental.** First a thin vertical slice through everything, then depth.

## 4. Architecture

```
┌────────────┐   Scenario (YAML)   ┌───────────────────────────┐
│  Scenario  │ ───────────────────▶│  Simulation core (SimPy)  │
│  Builder   │                     │  Model + processes        │
└────────────┘                     │  + strategies (plugins)   │
                                   └─────────────┬─────────────┘
 Real data ─▶ Importer ─┐                        │ writes
 (WMS/CSV)              ▼                        ▼
                  ┌──────────────────────────────────────┐
                  │   Event log (canonical schema)       │
                  └───────┬──────────────┬───────────────┘
                          ▼              ▼
                 KPI/analysis engine  API (FastAPI/WS) ─▶ Web UI
                          ▼             (live + replay)
                 Experiment runner / comparison sim↔real
```

### 4.1 Package structure (proposal)

```
warehousesim/
  core/          # Time, event log, RNG streams, simulation runner, registry
  model/         # Domain model (see 4.2)
  processes/     # inbound, putaway, storage, picking, packing, outbound, returns
  strategies/    # putaway/, dispatching/, scheduling/, replenishment/, routing/
  scenarios/     # Loading, validation, example scenarios (YAML)
  data/          # Importers (real → event log), exporters, calibration
  analysis/      # KPIs, comparison, validation sim↔real
  experiments/   # Replications, parameter sweeps, strategy comparison
  api/           # FastAPI, WebSocket streaming
ui/              # Frontend
tests/
docs/
```

### 4.2 Domain model

- **Layout/topology**: zones (goods receiving, storage, pack, shipping, returns, buffer), path graph with distances/capacities (aisles, intersections, docks). Coordinates for the UI.
- **Storage slots (locations)**: type (rack, block, floor, shelf), dimensions/load capacity, position in the graph, occupancy. Storage areas with zone rules (e.g. fast movers at the front).
- **Articles (SKU)**: dimensions, weight, stackability, packaging units (piece/carton/pallet), demand profile, properties (hazmat, refrigeration …).
- **Load units**: pallet, carton, container, single item – with repacking/breakdown operations.
- **Orders**: inbound advance notices/deliveries, customer orders (lines, priority, deadline/Cut-off), returns.
- **Resources**: workers (qualification, shifts, speed), equipment (hand pallet trucks, forklifts, carts) with capacity, pack stations, docks/ramps.
- **Time models**: travel/driving times, handling times (grab, place, scan, pack) as distributions or from data.
- **State machines** for order, order line, load unit, task → clean event derivation.

### 4.3 Processes (SimPy processes)

1. **Goods receiving**: delivery → dock → unloading → inspection/registration → staging.
2. **Putaway**: create task → assign resource → transport → choose slot (strategy) → store.
3. **Storage**: stock keeping per slot, replenishment, relocation, stocktaking events (later).
4. **Retrieval/picking**: order release → pick tasks (strategy: single/batch/zone/wave) → route planning → pick → drop-off.
5. **Packing**: pack station, consolidation, packaging selection, label.
6. **Shipping**: staging, loading, departure (carrier Cut-offs).
7. **Returns**: receipt → inspection → decision (restock / refurbish / dispose) → back into the cycle.

All processes run via **tasks**: a shared task pool from which dispatching assigns tasks to resources. This is the central lever for "different dispatching rules".

### 4.4 Strategy interfaces

| Interface | Decision | Examples to compare |
|---|---|---|
| `PutawayStrategy` | Where does the goods go? | random, nearest free slot, ABC/turnover, volume/size-based, zone assignment |
| `DispatchingRule` | Which task goes to which resource? | FIFO, shortest path, priority/deadline (EDD), slack, task bundling |
| `ReleaseScheduler` | When are orders released/bundled? | immediately, waves (time/quantity-based), batching, Cut-off-oriented |
| `PickRouting` | In which order/along which path? | S-shape, largest gap, nearest neighbor, optimal (TSP) |
| `ReplenishmentPolicy` | When/how to replenish? | min/max, demand-driven |
| `ReturnsPolicy` | Return → decision | always restock, by condition/rate |
| `StaffingPolicy` | Staff planning | fixed shifts, dynamic reallocation |

Registration by name (`strategies/registry`), selection in the scenario YAML, custom strategies can be added as a single Python file. Strategies get a **read-only view** of the state (no direct access to internals).

## 5. Event log (central schema)

Minimum fields: `ts`, `event_type`, `entity_type`, `entity_id`, `from_state`, `to_state`, `location_id`, `resource_id`, `order_id`, `sku_id`, `qty`, `attrs (JSON)`.
Additionally periodic **snapshots** (resource positions, occupancy) for smooth replay.
The same schema is filled by the real data importers → direct comparison.
The schema is versioned (`schema_version`) and documented early as a contract (`docs/event-schema.md`).

## 6. User interface

In stages:

1. **UI-0 (phase 1)**: choose scenario, start simulation, KPI table + simple charts (throughput, utilization, lead time).
2. **UI-1**: 2D layout view – zones, storage slots (fill level as color), resources as moving dots, orders as icons; time control (play/pause/speed/jump).
3. **UI-2**: inspection – click on order/worker/slot → history, current task; queue panels; bottleneck heatmap (paths, slots).
4. **UI-3**: side-by-side scenario/strategy comparison (A/B), change parameters live, sim-vs-real overlay.
5. **UI-4**: layout editor (draw zones/racks) – optional, only when it makes sense.

Technically: the backend streams events/snapshots via WebSocket; the frontend is a pure visualization of the event stream (the same code for live and replay).

## 7. Real data

Three uses, each with its own mode:

1. **Replay/reproduction**: real arrival, order and return data drive the simulation (instead of the random generator). Question: "If exactly this load came in – does the simulation behave like the real warehouse?"
2. **Calibration**: estimate distributions from real data (arrival rates, order sizes, pick/handling times, travel speeds) and write them into the scenario as parameters.
3. **Validation**: compare simulation KPIs and time series against real values (lead times, backlog, utilization, distribution tests, error metrics). Goal: documented deviations, not just "looks good".

And optionally a **strategy cross-check mode**: replay the real process *exactly* (take decisions from the data), then swap just one strategy → clean "what-if" statement.

Open / to be clarified: format of the real data (WMS export? scanner data? timestamp precision?), data protection, gaps in the data. → As soon as sample data exists, we build the importer against the real columns.

## 8. KPIs

- Throughput (lines/hour, orders/day), lead time per process step and overall
- On-time rate / Cut-off rate, backlog
- Resource utilization (staff, equipment, docks, pack stations), waiting times/queue lengths
- Travel distances, share of empty trips
- Storage utilization (slots/volume), slot occupancy by zone
- Return rate, restocking time
- Stock coverage, shortages (if replenishment is modeled)

Each KPI is a function over the event log → can be computed the same way for simulation and real data.

## 9. Experiments

- Multiple replications with different seeds, confidence intervals.
- Configurable warm-up phase and evaluation window.
- Parameter sweeps (e.g. staffing level × strategy), results as table/Parquet.
- Common random numbers for fair strategy comparisons.
- Later option: sensitivity analysis, optimization of strategy parameters.

## 10. Testing & quality

- Unit tests for model, strategies, time models.
- **Invariant tests** (hypothesis): stock never negative, no slot over-occupied, each item in exactly one place, order states only make legal transitions, event log complete without gaps.
- Determinism test (same seed ⇒ identical log).
- Analytical plausibility tests (e.g. simple queue against the M/M/1 formula).
- Golden master tests for example scenarios.
- CI (GitHub Actions): ruff, mypy, pytest.

## 11. Phases / milestones

**Phase 0 – Foundation** (small, fast)
- Repo setup (uv, pyproject, ruff, mypy, pytest, CI), package skeleton, `docs/`.
- Event log schema + writer, RNG streams, runner, scenario loader.
- *Result*: an empty simulation runs deterministically and writes a log.

**Phase 1 – Thin vertical slice**
- Minimal layout (1 inbound, 1 storage zone, 1 outbound), a few SKUs, 1 forklift/picker.
- Goods receiving → putaway → order → pick → shipping, one simple strategy each.
- KPI basics, CLI report, UI-0.
- *Result*: end-to-end run, visible and tested.

**Phase 2 – Domain depth**
- Path graph + distances, article sizes/slot types, load units, multiple resource types & shifts.
- Packing area, shipping with Cut-offs, returns area including flow back into storage.
- Task pool + dispatching interface; putaway/routing interfaces with 2–3 strategies each.
- UI-1 (2D live/replay).

**Phase 3 – Strategies & experiments**
- Release/wave/batching schedulers, replenishment, slotting variants.
- Experiment runner, replications, comparison reports, UI-3 (A/B comparison).

**Phase 4 – Real data**
- Importer(s) for real data source(s), canonical mapping.
- Replay mode, calibration, validation report sim↔real, cross-check mode.

**Phase 5 – Expansion**
- UI-2/UI-4 (inspection, layout editor), disruptions (breakdowns, sickness, peak times), optimizer, performance tuning for large scenarios.

Each phase ends with a working state, tests and short documentation; we adjust the plan after each phase.

## 12. Risks

| Risk | Countermeasure |
|---|---|
| Over-engineering before the first run | Keep phase 1 deliberately thin; extract interfaces only once 2 implementations exist |
| Simulation ≠ reality (unsuitable level of detail) | Review real data early; align the level of detail with the available data |
| Performance with many articles/slots | Indexes/spatial lookups for slot selection, precompute path distances (matrix/cache), profiling from phase 2 |
| UI couples to simulation internals | UI reads only the event stream/snapshots |
| Non-reproducible results | Seeds, versioned scenarios, determinism test in CI |
| Data quality of real data | Importer with validation report; model gaps explicitly |

## 13. Decisions (from the review)

1. **SimPy** instead of SymPy – confirmed.
2. **Real data**: does not exist yet → a synthetic generator (`data/synthetic.py`) produces the same tables that an importer for real data will later have to deliver (`Workload`).
3. **Path graph** with distances – implemented.
4. **UI**: Streamlit dashboard, local, with **2D animation** (Plotly frames) – implemented.
5. **Target size**: 1 month, ~10,000 orders, ~10,000 storage slots (default scenario `scenarios/baseline.yaml`, run ≈ 5 s).
6. **Forklift** as equipment that has to be operated (driver + forklift pool); everything else manual.
7. Code, UI and documentation in English. Results are committed and pushed directly.

## 14. Status

- [x] Phase 0: skeleton, event log (`docs/event-schema.md`), RNG streams, scenario loader, tests
- [x] Phase 1: flow inbound → putaway → pick → pack → shipping, returns, shifts, KPIs, CLI, dashboard (KPIs, 2D view, strategy comparison)
- [x] Phase 2: limited pack stations, aisle congestion (capacity per aisle), reserve/forward storage with replenishment, hazmat zone
- [x] Phase 3: batching (cart volume), zone dispatching, downstream_first, same_sku putaway, replications + confidence intervals + paired comparisons (`warehousesim sweep`)
- [x] Phase 4: WMS CSV import with cleaning report, replay, calibration of handling times, validation (KS, MAPE, task durations), putaway decision replay, fake real data set (`docs/real-data.md`)
- [x] Phase 5: inspection (order, worker Gantt, heatmaps), parametric layout editor with preview, disruptions (forklift breakdown, absence, demand surge), staffing optimizer, faster event construction (one month ≈ 3.6 s)

Putaway strategies: random, nearest, same_sku, abc (A close to the pack station), full_turnover (individual rank per article, static with prior knowledge), full_turnover_dynamic (rank only from past picks), replay.

Article sizes: length/width/height per article (volume derived from them); storage slots have dimensions (S/M/L), and an article may only be stored where it fits dimensionally. Oversize articles (approx. 3 %) are stored only in their own oversize area (floor slots), are picked by forklift (task `pick_forklift`) and are consolidated with the rest of the order at the pack station.

- [x] Phase 6: storage areas and processes
  - **Racking** (first 3 aisles, pallet slots, forklift + driver) and **Shelf** (small slots S/M, manual, hazmat aisle) plus oversize area; `layout.racking_aisles`.
  - **Goods receiving from the truck:** Shelf articles are **depalletized** (task `depalletize`, role `receiver`) and brought to the Shelf in portions (`putaway_shelf`) as long as the Shelf holds less than `forward_cover_days` of demand; otherwise the pallet stays in the Racking (reserve, replenishment by forklift). Racking articles (`racking` flag or too large for the Shelf) and oversize articles always go into the Racking by forklift as an **unopened pallet**.
  - **Heavy parts** (`heavy_kg`): team pick – two pickers with a **trolley** (`pick_team`, resource `trolleys`); the helper walks along and is occupied for that time (`assist`).
  - **Racking/oversize picks** by forklift (`pick_forklift`).
  - **Outbound:** customer orders → pack → shipping at the Cut-off. **Production orders** (`kind=production`) are collected in **Gitterboxen** (wire-mesh boxes) (resource `gitterboxen`, waiting time `gb_wait`) and driven to production by forklift (`deliver`, `layout.prod_distance`).
  - KPIs per order type (`on_time_rate_production`, `lead_time_h_mean_customer` …), team/forklift picks, depalletizations.

Known simplifications: no path capacity/congestion, packers without separate stations, trolley/Gitterbox without travel (count only), depalletizing area unlimited (staff only), shipping only at one daily Cut-off, storage only ~5 % full (synthetic load small compared to 10,000 slots).
