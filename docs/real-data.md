# Reale Daten anbinden

`python -m warehousesim real <ordner> [--calibrate] [--staffing 3,1,2] [--release batch]`

## Erwartete Dateien (CSV, Zeitstempel ISO, z. B. `2026-03-02 06:00:45`)
| Datei | Spalten | Pflicht |
|---|---|---|
| `orders.csv` | order_id, created_at, promised_ship_at, sku, qty [, order_type = customer|production] (eine Zeile je Position) | ja (promised_ship_at optional, sonst Cut-off-Regel) |
| `receipts.csv` | delivery_id, arrived_at, sku, qty (eine Zeile je Ladeeinheit) | ja |
| `returns.csv` | return_id, received_at, sku, qty | ja |
| `articles.csv` | sku, unit_volume_l [, hazmat, length_cm, width_cm, height_cm, oversize, weight_kg, racking] (ohne Maße: Würfel; ohne Flag: längste Seite >= 150 cm = übergroß; ohne `weight_kg`: nichts schwer; `racking`=Palette bleibt ungeöffnet im Racking) | ja |
| `stock.csv` | sku, qty (Anfangsbestand) | nein |
| `shipments.csv` | order_id, shipped_at (beobachteter Versand) | für Validierung |
| `tasks.csv` | task_type (pick/pick_team/pick_forklift/putaway/putaway_shelf/depalletize/pack/deliver/return_check/replenish), worker, started_at, finished_at | für Kalibrierung |
| `putaways.csv` | key (`<delivery_id>:<zeilenindex>`), node | für Entscheidungs-Replay |

Andere Spaltennamen: `import_wms(folder, mapping={"orders": {"ts": "Auftragseingang"}})`.
Der Import meldet bereinigte Zeilen (qty<=0, unbekannte Artikel, Duplikate, fehlende Volumina).

## Ablauf
1. **Replay**: Aufträge/Anlieferungen/Retouren treiben das Modell mit den echten Zeitpunkten.
2. **Validierung** (`analysis/validation.py`): Durchlaufzeit (Mittel, P50/P90/P95, KS-Abstand), Versand je Tag (MAPE), Aufgabendauern je Art.
3. **Kalibrierung** (`data/calibration.py`): skaliert Handlingzeiten je Aufgabenart, bis simulierte und beobachtete Mittelwerte passen.
   Wichtig: erst die *Struktur* (Freigabestrategie, Personal, Schichten) richtig abbilden, dann kalibrieren – sonst
   werden Strukturfehler in die Zeiten „hineinkalibriert“.
4. **Entscheidungs-Replay**: Einlagerstrategie `{"name": "replay", "path": "putaways.csv"}` spielt reale Einlagerorte nach; danach
   nur eine Strategie tauschen = saubere Was-wäre-wenn-Aussage.

## Ohne echte Daten üben
`python -m warehousesim.data.fake_real examples/fake_real` erzeugt eine „versteckte Realität“ (langsamere Zeiten,
Batching) im WMS-Format. Ohne Kalibrierung weichen Aufgabendauern um 13–24 % ab, danach unter 5 %.

## Grenzen
- Die Durchlaufzeit bis Versand wird vom täglichen Cut-off dominiert und ist daher ein schwaches Validierungskriterium;
  aussagekräftiger sind Aufgabendauern und Zeitpunkte „gepackt“, sobald echte Scans vorliegen.
- Wegzeiten werden nicht separat kalibriert (Laufgeschwindigkeit ist ein Modellparameter).
