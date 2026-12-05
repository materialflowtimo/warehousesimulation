# Event-Log-Schema (v1)

Ein Event pro Zeile, Zeit in Sekunden ab Simulationsstart (Tag 0, 00:00).
Spalten: `ts, event, entity_type, entity_id, worker, node, node_to, order_id, sku, qty, slot, volume, duration, info`.

| event | Bedeutung | wichtige Felder |
|---|---|---|
| `worker_defined` | Mitarbeiter, verfügbare Zeit | worker, info=Rolle, duration=Soll-Zeit |
| `stock_init` | Anfangsbestand | slot, node, sku, qty, volume |
| `order_arrived/released/cancelled` | Auftragslebenszyklus | order_id, info (due=…) |
| `line_short` | Position nicht lieferbar | order_id, sku, qty (Fehlmenge) |
| `task_created/start/end` | Aufgabe (info=pick/putaway/pack/return_check) | entity_id=task, worker, duration (start: Wartezeit; end: Dauer) |
| `move` | Wegstrecke (Pfad im Graph rekonstruierbar) | worker, node→node_to, duration, info=Meter |
| `picked` / `picked_order` | Entnahme / Auftrag am Packplatz | order_id, sku, qty, slot, volume |
| `packed` / `shipped` | Verpackt / Versand (info=on_time\|late) | order_id |
| `delivery_arrived`, `dock_assigned` | Anlieferung, Dock zugeteilt (duration=Wartezeit) | |
| `stored`, `putaway_blocked` | Einlagerung / kein Platz | slot, sku, qty, volume |
| `return_arrived/restocked/disposed` | Retourenfluss | sku, qty |

Reale Daten werden in dieses Schema (und das `Workload`-Format aus `warehousesim/data/synthetic.py`) übersetzt.
