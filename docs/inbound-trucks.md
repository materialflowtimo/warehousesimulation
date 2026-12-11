# Wareneingang per LKW (Tor, Entladen, Inbound-Bereich, Depalettieren)

Ohne diese Option erscheinen Lieferungen einfach am Wareneingang `IN`. Mit `inbound.trucks: true` läuft der Wareneingang als
Prozess:

1. **LKW kommt an** (`truck_arrived`) und wartet auf ein freies **Tor** (`docks`, im Beispiel 1). Docken: `truck_docked`
   (`duration` = Wartezeit am Tor).
2. **Entladen:** je Palette entsteht eine Aufgabe `unload`. Ein **Receiver** (Skill `depalletize`, bekommt `unload` automatisch)
   holt den **Stapler** an der Station `FK`, fährt zum `IN`, führt die Entlade-Phasen aus (`times.unload_steps`) und stellt die
   Palette in den **Inbound-Bereich** (`pallet_unloaded`). Danach bringt er den Stapler zurück. Phasen mit `scope: first` /
   `last` (LKW öffnen / Papiere übergeben) fallen nur einmal je LKW an. Der Stapler ist nur während einer Palette belegt, so
   kommen Einlagerungen und Nachschub dazwischen.
3. **Inbound-Bereich:** `inbound.buffer_pallets` Paletten passen gleichzeitig hin. Ist er voll, wartet der LKW am Tor
   (`inbound_full`, `duration` = Wartezeit) – das Tor bleibt belegt. Ein Platz wird frei, sobald die Palette eingelagert
   (Palettenregal / Racking) oder depalettiert ist.
4. **Was passiert mit der Palette?** Wie bisher entscheidet die Strategie **Inbound** (`strategies.storage`) und der
   Putaway-Teil der Engine:
   * **Depalettieren** (`depalletize`): Phasen `times.depal_steps` (Standard 5 Schritte: Folie ab, Deckel/Umreifung ab,
     Kartons abheben, scannen, auf den Wagen legen = 60 s je Palette + 4 s je Einheit), danach tragen die Receiver die Kartons
     in Portionen ins Shelf (`putaway_shelf`).
   * **Palette bleibt ganz:** Staplerfahrt ins Palettenlager (`putaway`, siehe `pallet-rack.md`). Ist das Regal voll, wird
     doch depalettiert (`rack_full`).

## LKW-Plan (`inbound.source`)

| source | Bedeutung |
|---|---|
| `deliveries` | Dummy: die erzeugten Lieferungen (eine Zeile = eine Palette) werden je Tag der Reihe nach auf `trucks_per_day` LKW verteilt; Ankunft zu den Stunden in `hours` (Standard 3 LKW um 7, 10, 13 Uhr). |
| `list` | `inbound.truck_list`: je LKW `id`, `day`, `hour`, `lines` (`sku`, `pallets`, `units_per_pallet`; 0 = volle Palette). Im Dashboard als Tabelle (Simulation run → 4 · Goods receipt). |
| `file` | CSV `truck_id,day,hour,sku,pallets,units_per_pallet`, Beispiel: `scenarios/trucks_dummy.csv` (Dummy-Zahlen, 5 Tage x 3 LKW). |

Unbekannte Artikelnummern brechen den Lauf mit einer Fehlermeldung ab. `day` zählt ab 0, `hour` ist die Uhrzeit (z. B. 7.5).

## Einstellungen / Ereignisse / KPIs

* Dashboard: *Simulation run → 4 · Goods receipt* (Tor, Platz im Inbound-Bereich, LKW-Plan, Entlade- und Depalettier-Phasen).
* YAML: `inbound:` (siehe `scenarios/plan_pallets.yaml`), `docks`, `times.unload_steps`, `times.depal_steps`.
* Ereignisse: `truck_arrived`, `truck_docked`, `pallet_unloaded`, `inbound_full`, `truck_departed`; die Phasen als
  `handling_step` mit `info` = `unload|Phase|i/n` bzw. `depal|Phase|i/n`.
* KPIs: `trucks_arrived`, `trucks_unloaded`, `truck_gate_wait_min_mean`, `truck_dwell_min_mean`, `inbound_full_h_total`.
* Voraussetzung: mindestens ein Stapler (`forklifts`) und Receiver mit Skill `depalletize`.
