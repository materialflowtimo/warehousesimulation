# Connecting real data

`python -m warehousesim real <folder> [--calibrate] [--staffing 3,1,2] [--release batch]`

## Expected files (CSV, ISO timestamps, e.g. `2026-03-02 06:00:45`)
| File | Columns | Required |
|---|---|---|
| `orders.csv` | order_id, created_at, promised_ship_at, sku, qty [, order_type = customer|production] (one row per order line) | yes (promised_ship_at optional, otherwise Cut-off rule) |
| `receipts.csv` | delivery_id, arrived_at, sku, qty (one row per load unit) | yes |
| `returns.csv` | return_id, received_at, sku, qty | yes |
| `articles.csv` | sku, unit_volume_l [, hazmat, length_cm, width_cm, height_cm, oversize, weight_kg, racking, handling, putaway_mode, fixed_location] (`handling`: direct | unpack (out of the carton, label on) | repack (out of the carton, repack + relabel), default direct; `putaway_mode`: fixed | chaotic (default chaotic, or fixed if `fixed_location` is given); `fixed_location`: bay node such as `A5_3` or one compartment `A5_3-2`; without dimensions: cube; without flag: longest side >= 150 cm = oversize; without `weight_kg`: nothing heavy; `racking`=pallet stays unopened in the Racking) | yes |
| `stock.csv` | sku, qty (initial stock) | no |
| `shipments.csv` | order_id, shipped_at (observed shipping) | for validation |
| `tasks.csv` | task_type (pick/pick_team/pick_forklift/putaway/putaway_shelf/depalletize/pack/deliver/return_check/replenish), worker, started_at, finished_at | for calibration |
| `putaways.csv` | key (`<delivery_id>:<zeilenindex>`), node | for decision replay |

Different column names: `import_wms(folder, mapping={"orders": {"ts": "Auftragseingang"}})`.
The import reports cleaned rows (qty<=0, unknown articles, duplicates, missing volumes).

## Workflow
1. **Replay**: orders/inbound deliveries/returns drive the model with the real timestamps.
2. **Validation** (`analysis/validation.py`): lead time (mean, P50/P90/P95, KS distance), shipments per day (MAPE), task durations per type.
3. **Calibration** (`data/calibration.py`): scales handling times per task type until simulated and observed means match.
   Important: first model the *structure* (release strategy, staffing, shifts) correctly, then calibrate – otherwise
   structural errors get "calibrated into" the times.
4. **Decision replay**: putaway strategy `{"name": "replay", "path": "putaways.csv"}` reproduces the real putaway locations; then
   swapping just one strategy = a clean what-if statement.

## Practicing without real data
`python -m warehousesim.data.fake_real examples/fake_real` generates a "hidden reality" (slower times,
batching) in WMS format. Without calibration, task durations deviate by 13–24 %; after calibration, by less than 5 %.

## Limitations
- The lead time until shipping is dominated by the daily Cut-off and is therefore a weak validation criterion;
  task durations and "packed" timestamps are more meaningful once real scans are available.
- Travel times are not calibrated separately (walking speed is a model parameter).
