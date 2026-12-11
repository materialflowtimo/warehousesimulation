# Warehouse-Simulation

Ereignisdiskrete Lagersimulation (Python + SimPy). Plan und Status: `PLAN.md`.

```bash
pip install -e ".[dev]"
streamlit run warehousesim/ui/dashboard.py                                # Dashboard (2D-Ansicht, KPIs, Vergleich, Inspektion)
python -m warehousesim run scenarios/baseline.yaml --out runs/baseline   # CLI-Lauf (Monat, 10k Aufträge)
python -m warehousesim sweep experiments/putaway_turnover.yaml           # Strategievergleich mit Konfidenzintervallen
python -m warehousesim real examples/fake_real --calibrate               # Realdaten importieren/validieren
pytest
```

## Auf einem anderen PC einrichten

```powershell
git clone -b pallet-rack-trucks-order-panel https://github.com/materialflowtimo/warehousesimulation.git
cd warehousesimulation
py -3.13 -m venv .venv313
.\.venv313\Scripts\activate
pip install -e ".[dev]"
streamlit run warehousesim/ui/dashboard.py
```

Nicht im Repository: die Python-Umgebung und `runs/` (gespeicherte Läufe, in `.gitignore`) – `runs/` bei Bedarf separat
kopieren. Python ab 3.11 genügt für die Simulation. Die Anbindung der externen Bibliothek `ware_ops_algos`
(`docs/external_algorithms.md`) ist optional und wird nur dafür gebraucht.

## Parameter ändern

Es gibt zwei Ebenen:

1. **Standardwerte in Dateien** – `scenarios/*.yaml`. `baseline.yaml` enthält *alle* Parameter mit Standardwert und
   Kommentaren (`python -m warehousesim dump` gibt dieselbe Liste aus). Eigene Varianten als neue Datei, die nur
   Änderungen enthält:
   ```yaml
   extends: baseline.yaml
   name: viel_uebergroesse
   workload: {oversize_share: 0.08}
   layout: {oversize_nodes: 12}
   ```
   Tippfehler in Schlüsseln werden als Fehler gemeldet. Das Dashboard lädt die gewählte Datei beim Start.
2. **Im Dashboard** (Tab *Simulation run*) – die Abschnitte 1–9 (Workload, Personal, Strategien mit Flowchart, Wareneingang,
   Picken, Packen, Layout und Palettenregal, Störungen, Anfangsbestand) starten mit den Werten der Datei. Unter
   **„10 · Advanced“** kannst du jeden beliebigen Parameter überschreiben (nur die geänderten Schlüssel eintragen), die
   vollständige aktuelle Konfiguration ansehen oder per **„Save“** als neue Szenario-Datei ablegen. Ganz oben fasst
   ein Kasten zusammen, was gerade eingeschaltet ist.

Reihenfolge: Datei → Regler → Advanced-Überschreibungen.

## Bereiche und Abläufe

| Bereich | Technik | Aufgaben |
|---|---|---|
| **Racking** (große Regale, Palettenplätze) | Stapler + Fahrer | `putaway` (Palette), `pick_forklift`, `replenish` |
| **Shelf** (kleine Plätze, manuell) | zu Fuß, Cart | `putaway_shelf`, `pick`, bei schweren Teilen `pick_team` (2 Personen + Trolley) |
| Wareneingang (LKW) | Tor, Receiver + Stapler | `unload` (Palette für Palette in den Inbound-Bereich), dann `depalletize` → Shelf oder Palette bleibt ganz → Racking / Palettenregal (`docs/inbound-trucks.md`) |
| Übergröße | Stapler | `pick_forklift` |
| Auslagern **Kunde** | Packplätze | `pick` → `pack` → Versand zum Cut-off |
| Auslagern **Produktion** | Gitterboxen + Stapler | Picks in Gitterbox gesammelt → `deliver` zur Produktion |

**Zwei Raster:** Das *Wegraster* (zone `walking`: `W3_10` = Gang 3, Zeile 10; Quergänge `FX3`/`BX3`; Hallen `IN`, `PACK`, `OUT`,
`RET`, `GB`, `PROD`, `OV1…`) ist das, worauf Menschen und Stapler laufen. Das *Fach-Raster* (zone `storage`: `A5_10` = Regalspalte 5,
Zeile 10) hat einen Knoten je Regalfach; je Gang gibt es zwei Regalspalten (links/rechts, Gang 3 → `A5`, `A6`). Die Benennung
entspricht `assets/shelf_locations.json`. Ein Fach ist ein Blatt: man erreicht es nur über seine Zugangs-Wegpunkte
(`layout.access_span`: 0 = nur direkt davor, 1 = auch die Nachbarpunkte); Arbeiter stehen beim Zugriff am besten Zugangspunkt.

**Gebäudeplan-Modus:** `scenarios/plan.yaml` (`layout.building_plan: true`, 12 Regalspalten × 22 Zeilen, Lücken in Zeile 7/15 der
inneren Spalten) nimmt Koordinaten und Streckenlängen aus `assets/shelf_locations.json` (inkl. `deleted_nodes`, `custom_nodes`,
`graph_edges`, `graph_overrides` aus dem Kalibrier-Werkzeug im Dashboard). Hintergrund: `assets/warehouse_layout.png`, sonst die
generische Skizze `assets/warehouse_layout_sketch.png/.pdf` (`python tools/make_layout_sketch.py`).

**Palettenregal:** Reihen `A13`…`A20` (je zwei pro Gang, 2–8 Reihen) links der Regalspalten mit Stapler-Station `FK`, Shelf-oder-Regal-Strategien, Picken
aus dem Regal und Nachschub durch den Wareneingang – siehe [docs/pallet-rack.md](docs/pallet-rack.md) und `scenarios/plan_pallets.yaml`.

Wichtige Parameter: `layout.racking_aisles`, `heavy_kg`, `trolleys`, `gitterboxen`, `forward_cover_days`,
`workload.racking_share`, `workload.production_share`, Zeiten unter `times.*`.

## Experiment-Plan (Excel / CSV / TXT)

Eine Zeile = ein Run, eine Spalte = ein Parameter. Vorlage: `experiments/plan_template.xlsx` (mit Hilfe-Blatt) oder
`.csv`; im Dashboard unter **„Experimente“** herunterladen und wieder hochladen.

| Spalte | Bedeutung |
|---|---|
| `run` | Name des Runs |
| `replications` / `seeds` | Wiederholungen (Seeds ab Basis-Seed) bzw. explizite Seeds `1,2,3` |
| `base` | Szenario-Datei aus `scenarios/` als Ausgangspunkt (z. B. `quick`) |
| `staffing` | Personal je Schicht `Kommissionierer/Fahrer/Packer[/Wareneingang]`, z. B. `3/2/2` oder `3/2/2/1` |
| `strategies.putaway` usw. | Strategie, mit Parametern: `batch(max_orders=3, interval_min=20)` |
| jeder andere Pfad | beliebiger Parameter aus `baseline.yaml`: `layout.aisles`, `workload.oversize_share`, `times.pick_base`, `forklifts`, `disruptions.surge_factor` … |

Leere Zelle = Wert der Basis. Fehler (unbekannte Spalte/Strategie, falscher Wert) werden vor dem Start mit
Zeilennummer gemeldet. Alle Runs laufen nacheinander; Ergebnis: Zusammenfassung (Mittel ± 95-%-KI bei Wiederholungen),
Einzelläufe, Download als Excel/CSV.

```bash
python -m warehousesim experiments plan.xlsx --out runs/exp1            # nacheinander
python -m warehousesim experiments plan.xlsx --out runs/exp1 --parallel 4
python -m warehousesim experiments x --template                         # Vorlage erzeugen
```
