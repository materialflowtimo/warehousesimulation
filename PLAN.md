# Warehouse-Simulation – Gesamtplan

Status: Entwurf v0.1 – zur gemeinsamen Abstimmung. Nichts davon ist in Stein gemeißelt.

## 1. Ziele

1. **Ein Warehouse abbilden**: Wareneingang, Einlagerung, (manuelles) Lager mit vielen Artikeln unterschiedlicher Größe, Auslagerung/Kommissionierung, Packbereich, Warenausgang, Retouren.
2. **Generisch & änderbar**: Layout, Prozesse, Ressourcen und Strategien sind Konfiguration/Plugins, nicht fest verdrahtet.
3. **Strategien vergleichen**: Einlagerung (Slotting), Dispatching (wer macht welche Aufgabe), Scheduling (Auftragsfreigabe, Wellen, Batches), Lagerbetrieb (Nachschub, Umlagerung) – austauschbar und unter gleichen Bedingungen testbar.
4. **Beobachten**: Benutzeroberfläche mit Live-/Replay-Ansicht und KPIs.
5. **Reale Daten**: echte Daten importieren, damit die Simulation „nachspielen“ und mit der Realität vergleichen (Validierung) bzw. aus ihnen kalibriert werden kann.

Nicht-Ziele (vorerst): 3D-Darstellung, Echtzeit-Anbindung an ein produktives WMS, Optimierungs-Solver (kommt später als Strategie-Plugin).

## 2. Technologie-Entscheidungen

| Thema | Vorschlag | Begründung |
|---|---|---|
| Sprache | Python ≥ 3.11 | gewünscht; großes Ökosystem für Daten |
| Simulationskern | **SimPy** (prozessbasierte ereignisdiskrete Simulation) | Hinweis: du schriebst „SymPy“ – das ist Computer-Algebra und nicht für DES gedacht. Ich gehe davon aus, dass **SimPy** gemeint ist. |
| Modelle/Config | pydantic + YAML | validierte, versionierbare Szenarien |
| Ereignisspeicher | Parquet (DuckDB zum Abfragen) oder SQLite | Event-Log ist die zentrale Schnittstelle |
| Backend/API | FastAPI + WebSocket | Simulation steuern, Events streamen |
| Frontend | Web (TypeScript + Canvas/PixiJS für Layout, einfache Charts für KPIs) | Beobachten im Browser, kein Desktop-Install |
| Tests | pytest + hypothesis | Determinismus & Invarianten prüfen |
| Tooling | uv, ruff, mypy | |

Frühe Option: Phase-1-UI in **Streamlit/Plotly** statt eigenem Frontend, wenn schnell etwas Sichtbares gewünscht ist; das Event-Log-Konzept macht den Wechsel später billig.

## 3. Leitprinzipien

- **Event-Log als Single Source of Truth.** Die Simulation schreibt *nur* ein strukturiertes Ereignisprotokoll (wer/was/wo/wann/Zustandsübergang). UI, KPIs, Replay und Vergleich mit Realdaten lesen alle dasselbe Format. Reale Daten werden in dasselbe Format übersetzt → Sim und Realität sind direkt vergleichbar.
- **Trennung Mechanik ↔ Politik.** Das Modell beschreibt *was möglich ist* (Wege, Zeiten, Kapazitäten); Strategien entscheiden *was getan wird*. Strategien sind Klassen hinter schmalen Interfaces.
- **Deterministisch & reproduzierbar.** Ein Seed + eine Szenario-Datei → identisches Ergebnis. Eigene RNG-Streams pro Zufallsquelle (common random numbers für faire Strategievergleiche).
- **Daten statt Code.** Layout, Artikelstamm, Ressourcen, Zeiten, Nachfrage in Konfigurationsdateien.
- **Inkrementell.** Erst ein dünner vertikaler Schnitt durch alles, dann Tiefe.

## 4. Architektur

```
┌────────────┐   Szenario (YAML)   ┌───────────────────────────┐
│  Szenario  │ ───────────────────▶│  Simulationskern (SimPy)  │
│  Builder   │                     │  Modell + Prozesse        │
└────────────┘                     │  + Strategien (Plugins)   │
                                   └─────────────┬─────────────┘
 Realdaten ─▶ Importer ─┐                        │ schreibt
 (WMS/CSV)              ▼                        ▼
                  ┌──────────────────────────────────────┐
                  │   Event-Log (kanonisches Schema)     │
                  └───────┬──────────────┬───────────────┘
                          ▼              ▼
                 KPI/Analyse-Engine   API (FastAPI/WS) ─▶ Web-UI
                          ▼             (Live + Replay)
                 Experiment-Runner / Vergleich Sim↔Real
```

### 4.1 Paketstruktur (Vorschlag)

```
warehousesim/
  core/          # Zeit, Event-Log, RNG-Streams, Simulations-Runner, Registry
  model/         # Domänenmodell (siehe 4.2)
  processes/     # inbound, putaway, storage, picking, packing, outbound, returns
  strategies/    # putaway/, dispatching/, scheduling/, replenishment/, routing/
  scenarios/     # Laden, Validieren, Beispiel-Szenarien (YAML)
  data/          # Importer (real → Event-Log), Exporter, Kalibrierung
  analysis/      # KPIs, Vergleich, Validierung Sim↔Real
  experiments/   # Replikationen, Parameter-Sweeps, Strategievergleich
  api/           # FastAPI, WebSocket-Streaming
ui/              # Frontend
tests/
docs/
```

### 4.2 Domänenmodell

- **Layout/Topologie**: Zonen (Wareneingang, Lager, Pack, WA, Retoure, Puffer), Wegegraph mit Distanzen/Kapazitäten (Gänge, Kreuzungen, Docks). Koordinaten für die UI.
- **Lagerplätze (Locations)**: Typ (Regal, Block, Boden, Fachboden), Maße/Tragfähigkeit, Position im Graph, Belegung. Lagerbereiche mit Zonen-Regeln (z. B. Schnelldreher vorn).
- **Artikel (SKU)**: Maße, Gewicht, Stapelbarkeit, Gebindeeinheiten (Stück/Karton/Palette), Nachfrageprofil, Eigenschaften (Gefahrgut, Kühlung …).
- **Ladeeinheiten**: Palette, Karton, Behälter, Einzelstück – mit Umpack-/Vereinzelungsvorgängen.
- **Aufträge**: Wareneingangs-Avise/Lieferungen, Kundenaufträge (Positionen, Priorität, Deadline/Cut-off), Retouren.
- **Ressourcen**: Mitarbeiter (Qualifikation, Schichten, Geschwindigkeit), Geräte (Handhubwagen, Stapler, Wagen) mit Kapazität, Packplätze, Docks/Rampen.
- **Zeitmodelle**: Weg-/Fahrzeiten, Handlingzeiten (greifen, ablegen, scannen, packen) als Verteilungen oder aus Daten.
- **Zustandsmaschinen** für Auftrag, Position, Ladeeinheit, Aufgabe (Task) → saubere Event-Ableitung.

### 4.3 Prozesse (SimPy-Prozesse)

1. **Wareneingang**: Anlieferung → Dock → Entladen → Prüfung/Erfassung → Bereitstellung.
2. **Einlagerung (Putaway)**: Aufgabe erzeugen → Ressource zuweisen → Transport → Platz wählen (Strategie) → Einlagern.
3. **Lager**: Bestandsführung pro Platz, Nachschub, Umlagerung, Inventur-Events (später).
4. **Auslagerung/Kommissionierung**: Auftragsfreigabe → Pick-Aufgaben (Strategie: Einzel/Batch/Zone/Welle) → Wegeplanung → Pick → Abgabe.
5. **Packen**: Pack-Station, Konsolidierung, Verpackungsauswahl, Etikett.
6. **Warenausgang**: Staging, Verladung, Abfahrt (Carrier-Cut-offs).
7. **Retouren**: Annahme → Prüfung → Entscheidung (Wiedereinlagern / Aufarbeiten / Entsorgen) → zurück in Kreislauf.

Alle Prozesse laufen über **Tasks**: ein gemeinsamer Aufgabenpool, aus dem das Dispatching Aufgaben an Ressourcen vergibt. Das ist der zentrale Hebel für „verschiedene Dispatching-Regeln“.

### 4.4 Strategie-Interfaces

| Interface | Entscheidung | Beispiele zum Vergleichen |
|---|---|---|
| `PutawayStrategy` | Wohin kommt Ware? | zufällig, nächster freier Platz, ABC/Umschlagshäufigkeit, volumen-/größenbasiert, Zonenzuordnung |
| `DispatchingRule` | Welche Aufgabe bekommt welche Ressource? | FIFO, nächster Weg, Priorität/Deadline (EDD), Slack, Aufgabenbündelung |
| `ReleaseScheduler` | Wann werden Aufträge freigegeben/gebündelt? | sofort, Wellen (zeit-/mengenbasiert), Batching, Cut-off-orientiert |
| `PickRouting` | In welcher Reihenfolge/auf welchem Weg? | S-Form, Largest-Gap, Nearest-Neighbor, optimal (TSP) |
| `ReplenishmentPolicy` | Wann/wie Nachschub? | Min/Max, Bedarfsgetrieben |
| `ReturnsPolicy` | Retoure → Entscheidung | immer wiedereinlagern, nach Zustand/Quote |
| `StaffingPolicy` | Personalplanung | feste Schichten, dynamische Umverteilung |

Registrierung per Name (`strategies/registry`), Auswahl im Szenario-YAML, eigene Strategien als einzelne Python-Datei hinzufügbar. Strategien bekommen eine **lesende Sicht** auf den Zustand (kein direkter Zugriff auf Interna).

## 5. Event-Log (zentrales Schema)

Minimalfelder: `ts`, `event_type`, `entity_type`, `entity_id`, `from_state`, `to_state`, `location_id`, `resource_id`, `order_id`, `sku_id`, `qty`, `attrs (JSON)`.
Zusätzlich periodische **Snapshots** (Positionen der Ressourcen, Belegung) für flüssiges Replay.
Dasselbe Schema wird von den Realdaten-Importern gefüllt → direkter Vergleich.
Schema wird versioniert (`schema_version`) und früh als Vertrag dokumentiert (`docs/event-schema.md`).

## 6. Benutzeroberfläche

Stufenweise:

1. **UI-0 (Phase 1)**: Szenario wählen, Simulation starten, KPI-Tabelle + einfache Charts (Durchsatz, Auslastung, Durchlaufzeit).
2. **UI-1**: 2D-Layoutansicht – Zonen, Lagerplätze (Füllgrad als Farbe), Ressourcen als bewegte Punkte, Aufträge als Icons; Zeitsteuerung (Play/Pause/Geschwindigkeit/Springen).
3. **UI-2**: Inspektion – Klick auf Auftrag/Mitarbeiter/Platz → Historie, aktuelle Aufgabe; Warteschlangen-Panels; Engpass-Heatmap (Wege, Plätze).
4. **UI-3**: Szenario-/Strategievergleich nebeneinander (A/B), Parameter live ändern, Sim-vs-Real-Overlay.
5. **UI-4**: Layout-Editor (Zonen/Regale zeichnen) – optional, erst wenn sinnvoll.

Technisch: Backend streamt Events/Snapshots per WebSocket; das Frontend ist eine reine Visualisierung des Event-Streams (derselbe Code für Live und Replay).

## 7. Reale Daten

Drei Verwendungen, jeweils eigener Modus:

1. **Replay/Nachbildung**: Reale Ankunfts-, Auftrags- und Retourendaten treiben die Simulation (statt Zufallsgenerator). Frage: „Wenn genau diese Last kam – verhält sich die Sim wie das echte Lager?“
2. **Kalibrierung**: Aus Realdaten Verteilungen schätzen (Ankunftsraten, Auftragsgrößen, Pick-/Handlingzeiten, Wegegeschwindigkeiten), als Parameter ins Szenario schreiben.
3. **Validierung**: Sim-KPIs und Zeitverläufe gegen Realwerte vergleichen (Durchlaufzeiten, Backlog, Auslastung, Verteilungstests, Fehlerkennzahlen). Ziel: dokumentierte Abweichungen, nicht nur „sieht gut aus“.

Und optional ein **Strategie-Gegenprobe-Modus**: Real ablaufenden Prozess *exakt* nachspielen (Entscheidungen aus den Daten übernehmen), anschließend nur eine Strategie tauschen → saubere „Was-wäre-wenn“-Aussage.

Offen/ zu klären: Format der Realdaten (WMS-Export? Scannerdaten? Zeitstempelgenauigkeit?), Datenschutz, Lücken in den Daten. → Sobald Beispieldaten existieren, bauen wir den Importer gegen die echten Spalten.

## 8. KPIs

- Durchsatz (Zeilen/Stunde, Aufträge/Tag), Durchlaufzeit je Prozessschritt und gesamt
- Termintreue / Cut-off-Quote, Backlog
- Ressourcenauslastung (Personal, Geräte, Docks, Packplätze), Wartezeiten/Queue-Längen
- Wegstrecken, Leerfahrtenanteil
- Lagerauslastung (Platz/Volumen), Platzbelegung nach Zonen
- Retourenquote, Wiedereinlagerungszeit
- Bestandsreichweite, Fehlmengen (wenn Nachschub modelliert)

Jede KPI ist eine Funktion über dem Event-Log → gleich für Sim und Realdaten berechenbar.

## 9. Experimente

- Mehrere Replikationen mit unterschiedlichen Seeds, Konfidenzintervalle.
- Aufwärmphase (Warm-up) und Auswertungsfenster konfigurierbar.
- Parameter-Sweeps (z. B. Personalstärke × Strategie), Ergebnis als Tabelle/Parquet.
- Common Random Numbers für faire Strategievergleiche.
- Spätere Option: Sensitivitätsanalyse, Optimierung der Strategieparameter.

## 10. Testen & Qualität

- Unit-Tests für Modell, Strategien, Zeitmodelle.
- **Invarianten-Tests** (hypothesis): Bestand nie negativ, kein Platz überbelegt, jede Ware genau an einem Ort, Auftragszustände nur legale Übergänge, Event-Log lückenlos.
- Determinismus-Test (gleicher Seed ⇒ identisches Log).
- Analytische Plausibilitätstests (z. B. einfache Warteschlange gegen M/M/1-Formel).
- Golden-Master-Tests für Beispielszenarien.
- CI (GitHub Actions): ruff, mypy, pytest.

## 11. Phasen / Meilensteine

**Phase 0 – Fundament** (klein, schnell)
- Repo-Setup (uv, pyproject, ruff, mypy, pytest, CI), Paketgerüst, `docs/`.
- Event-Log-Schema + Writer, RNG-Streams, Runner, Szenario-Loader.
- *Ergebnis*: leere Sim läuft deterministisch und schreibt ein Log.

**Phase 1 – Dünner vertikaler Schnitt**
- Minimales Layout (1 Eingang, 1 Lagerzone, 1 Ausgang), wenige SKUs, 1 Stapler/Picker.
- Wareneingang → Einlagerung → Auftrag → Pick → Versand, je eine einfache Strategie.
- KPI-Basis, CLI-Report, UI-0.
- *Ergebnis*: End-to-End-Durchlauf, sichtbar und getestet.

**Phase 2 – Domänentiefe**
- Wegegraph + Distanzen, Artikelgrößen/Platztypen, Ladeeinheiten, mehrere Ressourcentypen & Schichten.
- Packbereich, Warenausgang mit Cut-offs, Retourenbereich inkl. Rückfluss ins Lager.
- Aufgabenpool + Dispatching-Interface; Putaway-/Routing-Interfaces mit jeweils 2–3 Strategien.
- UI-1 (2D-Live/Replay).

**Phase 3 – Strategien & Experimente**
- Release-/Wellen-/Batching-Scheduler, Nachschub, Slotting-Varianten.
- Experiment-Runner, Replikationen, Vergleichsberichte, UI-3 (A/B-Vergleich).

**Phase 4 – Realdaten**
- Importer für echte Datenquelle(n), kanonisches Mapping.
- Replay-Modus, Kalibrierung, Validierungsbericht Sim↔Real, Gegenprobe-Modus.

**Phase 5 – Ausbau**
- UI-2/UI-4 (Inspektion, Layout-Editor), Störungen (Ausfälle, Krankheit, Stoßzeiten), Optimierer, Performance-Tuning für große Szenarien.

Jede Phase endet mit lauffähigem Stand, Tests und kurzer Doku; wir passen den Plan nach jeder Phase an.

## 12. Risiken

| Risiko | Gegenmaßnahme |
|---|---|
| Überdesign vor dem ersten Lauf | Phase 1 bewusst dünn; Interfaces erst extrahieren, wenn 2 Implementierungen existieren |
| Sim ≠ Realität (Detailgrad unpassend) | früh Realdaten sichten; Detailgrad an verfügbaren Daten ausrichten |
| Performance bei vielen Artikeln/Plätzen | Indizes/Spatial-Lookups für Platzwahl, Wegedistanzen vorberechnen (Matrix/Cache), Profiling ab Phase 2 |
| UI koppelt sich an Sim-Interna | UI liest nur Event-Stream/Snapshots |
| Nicht reproduzierbare Ergebnisse | Seeds, versionierte Szenarien, Determinismus-Test in CI |
| Datenqualität der Realdaten | Importer mit Validierungsbericht; Lücken explizit modellieren |

## 13. Entscheidungen (aus der Abstimmung)

1. **SimPy** statt SymPy – bestätigt.
2. **Realdaten**: existieren noch nicht → synthetischer Generator (`data/synthetic.py`) erzeugt dieselben Tabellen, die später ein Importer für echte Daten liefern muss (`Workload`).
3. **Wegegraph** mit Distanzen – umgesetzt.
4. **UI**: Streamlit-Dashboard, lokal, mit **2D-Animation** (Plotly-Frames) – umgesetzt.
5. **Zielgröße**: 1 Monat, ~10.000 Aufträge, ~10.000 Lagerplätze (Default-Szenario `scenarios/baseline.yaml`, Lauf ≈ 5 s).
6. **Stapler** als Gerät, das bedient werden muss (Fahrer + Stapler-Pool); Rest manuell.
7. Code Englisch, UI/Doku Deutsch. Ergebnisse werden direkt committet und gepusht.

## 14. Status

- [x] Phase 0: Gerüst, Event-Log (`docs/event-schema.md`), RNG-Streams, Szenario-Loader, Tests
- [x] Phase 1: Durchlauf Eingang → Einlagerung → Pick → Pack → Versand, Retouren, Schichten, KPIs, CLI, Dashboard (KPIs, 2D-Ansicht, Strategievergleich)
- [x] Phase 2: begrenzte Packplätze, Gangstaus (Kapazität je Gang), Reserve-/Vorderlager mit Nachschub, Gefahrgut-Zone
- [x] Phase 3: Batching (Cart-Volumen), Zonen-Dispatching, downstream_first, same_sku-Einlagerung, Replikationen + Konfidenzintervalle + gepaarte Vergleiche (`warehousesim sweep`)
- [x] Phase 4: WMS-CSV-Import mit Bereinigungsbericht, Replay, Kalibrierung der Handlingzeiten, Validierung (KS, MAPE, Aufgabendauern), Entscheidungs-Replay Einlagerung, Fake-Real-Datensatz (`docs/real-data.md`)
- [x] Phase 5: Inspektion (Auftrag, Mitarbeiter-Gantt, Heatmaps), parametrischer Layout-Editor mit Vorschau, Störungen (Stapler-Ausfall, Abwesenheit, Nachfragespitze), Personal-Optimierer, schnellerer Event-Aufbau (Monat ≈ 3,6 s)

Einlagerstrategien: random, nearest, same_sku, abc (A nah am Packplatz), full_turnover (Einzelrang je Artikel, statisch mit Vorwissen), full_turnover_dynamic (Rang nur aus bisherigen Picks), replay.

Artikelgrößen: je Artikel Länge/Breite/Höhe (Volumen daraus abgeleitet); Lagerplätze haben Maße (S/M/L), ein Artikel darf nur dort liegen, wo er maßlich passt. Übergroße Artikel (ca. 3 %) lagern nur im eigenen Übergrößen-Bereich (Bodenplätze), werden per Stapler gepickt (Aufgabe `pick_forklift`) und mit dem Rest des Auftrags am Packplatz zusammengeführt.

- [x] Phase 6: Lagerbereiche und Prozesse
  - **Racking** (erste 3 Gänge, Palettenplätze, Stapler + Fahrer) und **Shelf** (kleine Plätze S/M, manuell, Gefahrgut-Gang) plus Übergrößen-Bereich; `layout.racking_aisles`.
  - **Wareneingang vom LKW:** Shelf-Artikel werden **depalletiert** (Aufgabe `depalletize`, Rolle `receiver`) und portionsweise ins Shelf gebracht (`putaway_shelf`), solange das Shelf weniger als `forward_cover_days` Bedarf hält; sonst bleibt die Palette im Racking (Reserve, Nachschub per Stapler). Racking-Artikel (`racking`-Flag oder zu groß fürs Shelf) und Übergrößen kommen immer als **ungeöffnete Palette** per Stapler ins Racking.
  - **Schwere Teile** (`heavy_kg`): Team-Pick – zwei Picker mit **Trolley** (`pick_team`, Ressource `trolleys`); der Helfer läuft mit und ist in der Zeit belegt (`assist`).
  - **Racking-/Übergrößen-Picks** per Stapler (`pick_forklift`).
  - **Auslagern:** Kundenaufträge → packen → Versand zum Cut-off. **Produktionsaufträge** (`kind=production`) werden in **Gitterboxen** gesammelt (Ressource `gitterboxen`, Wartezeit `gb_wait`) und per Stapler zur Produktion gefahren (`deliver`, `layout.prod_distance`).
  - KPIs je Auftragsart (`on_time_rate_production`, `lead_time_h_mean_customer` …), Team-/Stapler-Picks, Depalettierungen.

- [x] Phase 7: Zweites Raster – Wegraster (Laufpunkte) + Fach-Raster (ein Knoten je Regalfach, links/rechts), Zugriff nur von definierten Zugangs-Wegpunkten (`access_span`, `bay_offset`).

Bekannte Vereinfachungen: keine Wegekapazität/Staus, Packer ohne separate Stationen, Trolley/Gitterbox ohne Wege (nur Anzahl), Depalettierplatz unbegrenzt (nur Personal), Versand nur zu einem täglichen Cut-off, Lager nur ~5 % gefüllt (synthetische Last klein gegen 10.000 Plätze).
