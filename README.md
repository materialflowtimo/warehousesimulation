# Warehouse Simulation

Discrete-event warehouse simulation (Python + SimPy). Plan and status: `PLAN.md`.

```bash
pip install -e ".[dev]"
streamlit run warehousesim/ui/dashboard.py                                # Dashboard (parameters, 2D view, KPIs, comparison, inspection)
python -m warehousesim run scenarios/baseline.yaml --out runs/baseline   # CLI run (one month, 10k orders)
python -m warehousesim sweep experiments/putaway_turnover.yaml           # Strategy comparison with confidence intervals
python -m warehousesim real examples/fake_real --calibrate               # Import/validate real data
pytest
```

## Changing parameters

There are two levels:

1. **Default values in files** – `scenarios/*.yaml`. `baseline.yaml` contains *all* parameters with their default
   values and comments (`python -m warehousesim dump` prints the same list). Create your own variants as a new file
   that contains only the changes:
   ```yaml
   extends: baseline.yaml
   name: viel_uebergroesse
   workload: {oversize_share: 0.08}
   layout: {oversize_nodes: 12}
   ```
   Typos in keys are reported as errors. The dashboard loads the selected file on startup.
2. **In the dashboard** – the controls in the **"Parameters"** tab start with the values from the file. Under
   **"Advanced (YAML)"** you can override any parameter (enter only the changed keys), view or download the complete
   current configuration, or store it as a new scenario file via **"Save"**.

Order of precedence: file → "Parameters" tab → Advanced overrides.

## Areas and processes

| Area | Equipment | Tasks |
|---|---|---|
| **Racking** (large racks, pallet slots) | Forklift + driver | `putaway` (pallet), `pick_forklift`, `replenish` |
| **Shelf** (small slots, manual) | On foot, cart | `putaway_shelf`, `pick`, for heavy parts `pick_team` (2 people + trolley) |
| Goods receiving (truck) | Unloading docks, depalletizing staff | Shelf articles `depalletize` → Shelf; Racking articles stay unopened on the pallet → Racking |
| Oversize | Forklift | `pick_forklift` |
| Outbound **customer** | Pack stations | `pick` → `pack` → shipping at the Cut-off |
| Outbound **production** | Gitterboxen (wire-mesh boxes) + forklift | Picks collected in a Gitterbox → `deliver` to production |

Key parameters: `layout.racking_aisles`, `heavy_kg`, `trolleys`, `gitterboxen`, `forward_cover_days`,
`workload.racking_share`, `workload.production_share`, times under `times.*`.

## Experiment plan (Excel / CSV / TXT)

One row = one run, one column = one parameter. Template: `experiments/plan_template.xlsx` (with a "Help" sheet) or
`.csv`; download it from the dashboard under **"Experiments"** and upload it again there.

| Column | Meaning |
|---|---|
| `run` | Name of the run |
| `replications` / `seeds` | Replications (seeds counted up from the base seed) or explicit seeds `1,2,3` |
| `base` | Scenario file from `scenarios/` as the starting point (e.g. `quick`) |
| `staffing` | Staff per shift `pickers/drivers/packers[/goods receiving]`, e.g. `3/2/2` or `3/2/2/1` |
| `strategies.putaway` etc. | Strategy, with parameters: `batch(max_orders=3, interval_min=20)` |
| any other path | any parameter from `baseline.yaml`: `layout.aisles`, `workload.oversize_share`, `times.pick_base`, `forklifts`, `disruptions.surge_factor` … |

Empty cell = value from the base. Errors (unknown column/strategy, invalid value) are reported with the row number
before the start. All runs execute one after another; result: summary (mean ± 95 % CI for replications),
individual runs, download as Excel/CSV.

```bash
python -m warehousesim experiments plan.xlsx --out runs/exp1            # sequentially
python -m warehousesim experiments plan.xlsx --out runs/exp1 --parallel 4
python -m warehousesim experiments x --template                         # generate template
```
