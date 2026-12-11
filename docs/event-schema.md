# Event log schema (v1)

One event per row, time in seconds since simulation start (day 0, 00:00).
Columns: `ts, event, entity_type, entity_id, worker, node, node_to, order_id, sku, qty, slot, volume, duration, info`.

| event | Meaning | Key fields |
|---|---|---|
| `worker_defined` | Worker, available time | worker, info=role, duration=planned time |
| `stock_init` | Initial stock | slot, node, sku, qty, volume |
| `order_arrived/released/cancelled` | Order lifecycle | order_id, info (due=…) |
| `line_short` | Order line cannot be fulfilled | order_id, sku, qty (shortage) |
| `task_created/start/end` | Task (info=pick/pick_team/pick_forklift/putaway/putaway_shelf/depalletize/replenish/pack/deliver/return_check; for team picks there is additionally a `task_start/end` for the helper with info=assist) | entity_id=task, worker, duration (start: waiting time; end: duration) |
| `move` | Travel (path in the graph can be reconstructed) | worker, node→node_to, duration, info=meters |
| `picked` / `picked_order` | Pick / order complete at the pack station | order_id, sku, qty, slot, volume |
| `packed` / `shipped` | Packed / shipped (info=on_time\|late) | order_id |
| `delivery_arrived`, `dock_assigned` | Inbound delivery, dock assigned (duration=waiting time) | |
| `depalletized` | Pallet opened in goods receiving (Shelf articles) | sku, qty |
| `gb_wait` | Production order waits for a free Gitterbox (wire-mesh box) | order_id, qty=boxes required |
| `shipped` | Customer order shipped **or** production order handed over to production | info=on_time/late |
| `stored`, `putaway_blocked` | Putaway / no storage slot available | slot, sku, qty, volume |
| `rack_pick` | Pallet rack: carton taken from a rack pallet (duration = extra time, info `level n`; followed by `picked`) | order_id, sku, qty, slot, node |
| `rack_full` | Pallet rack: no free pallet place, the pallet is depalletized to the Shelf instead | sku, qty, volume |
| `return_arrived/restocked/disposed` | Returns flow | sku, qty |

Real data is translated into this schema (and into the `Workload` format from `warehousesim/data/synthetic.py`).

| event | entity | Bedeutung |
|---|---|---|
| `truck_arrived` / `truck_docked` / `truck_departed` | truck | LKW kommt an / steht am Tor (`duration` = Wartezeit) / ist entladen und fährt weg (`duration` = Standzeit); `qty` = Paletten |
| `pallet_unloaded` | delivery | Palette steht im Inbound-Bereich (`info` = LKW) |
| `inbound_full` | truck | LKW wartet, weil der Inbound-Bereich voll ist (`duration`) |

Siehe `docs/inbound-trucks.md`.
