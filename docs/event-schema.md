# Event-Log-Schema (v1)

Ein Event pro Zeile, Zeit in Sekunden ab Simulationsstart (Tag 0, 00:00).
Spalten: `ts, event, entity_type, entity_id, worker, node, node_to, order_id, sku, qty, slot, volume, duration, info`.

| event | Bedeutung | wichtige Felder |
|---|---|---|
| `worker_defined` | Mitarbeiter, verfügbare Zeit | worker, info=Rolle, duration=Soll-Zeit |
| `stock_init` | Anfangsbestand | slot, node, sku, qty, volume |
| `order_arrived/released/cancelled` | Auftragslebenszyklus | order_id, info (due=…) |
| `line_short` | Position nicht lieferbar | order_id, sku, qty (Fehlmenge) |
| `task_created/start/end` | Aufgabe (info=pick/pick_team/pick_forklift/putaway/putaway_shelf/depalletize/replenish/pack/deliver/return_check; bei Team-Picks zusätzlich ein `task_start/end` des Helfers mit info=assist) | entity_id=task, worker, duration (start: Wartezeit; end: Dauer) |
| `move` | Wegstrecke (Pfad im Graph rekonstruierbar) | worker, node→node_to, duration, info=Meter |
| `picked` / `picked_order` | Entnahme / Auftrag am Packplatz | order_id, sku, qty, slot, volume |
| `packed` / `shipped` | Verpackt / Versand (info=on_time\|late) | order_id |
| `delivery_arrived`, `dock_assigned` | Anlieferung, Dock zugeteilt (duration=Wartezeit) | |
| `depalletized` | Palette im Wareneingang geöffnet (Shelf-Artikel) | sku, qty |
| `gb_wait` | Produktionsauftrag wartet auf freie Gitterbox | order_id, qty=benötigte Boxen |
| `shipped` | Kundenauftrag versendet **oder** Produktionsauftrag an die Produktion übergeben | info=on_time/late |
| `stored`, `putaway_blocked` | Einlagerung / kein Platz | slot, sku, qty, volume |
| `return_arrived/restocked/disposed` | Retourenfluss | sku, qty |

Reale Daten werden in dieses Schema (und das `Workload`-Format aus `warehousesim/data/synthetic.py`) übersetzt.
