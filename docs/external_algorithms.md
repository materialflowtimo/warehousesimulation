# Externe Algorithmen (Batching, Routing, Scheduling)

## Was es im Modell heute gibt

| Bereich | Einstellung (`strategies.…`) | Verfügbar |
|---|---|---|
| Batching / Pick-Liste | `release: {name: pick_list, …}` | `batch_size` (1 = je Auftrag eine Tour), `batch_method`: `fcfs`, `aisle_overlap`, `due_date`, `external:pkg.mod:fn`; `sort`: `fcfs`, `due_date`; `max_wait_min`; `release_times` (Uhrzeiten); `cart_volume` |
| Weitere Freigaben | `release` | `immediate`, `wave` (Intervall), `batch` (Intervall + Gang-Überlappung) |
| Routing (Reihenfolge der Stopps einer Tour) | `routing` | `as_given`, `nearest_neighbor`, `s_shape`, `external` |
| Scheduling (welche Aufgabe als Nächstes) | `dispatching` | `fifo`, `nearest`, `edd`, `downstream_first`, `zone`, `external` |
| Einlagerung | `putaway` | `random`, `nearest`, `same_sku`, `abc`, `full_turnover`, `full_turnover_dynamic` |

Auftragsstruktur (`workload`): `lines_min/lines_max` (1–20 Positionen je Auftrag), `qty_min/qty_max` (1–50 Stück je
Position, immer derselbe Artikel), Verteilung `poisson` (mit `lines_mean` / `qty_mean`) oder `uniform`.

## Eigene / externe Funktionen einhängen

Eine externe Funktion wird als `"paket.modul:funktion"` angegeben; weitere YAML-Parameter kommen als Keyword-Argumente an.

```yaml
strategies:
  routing:     {name: external, function: "mein_paket.routen:tour", algorithmus: tsp}
  dispatching: {name: external, function: "mein_paket.sched:waehle"}
  release:     {name: pick_list, batch_size: 4, batch_method: "external:mein_paket.batching:gruppiere"}
```

* Routing: `tour(sim, start, stops, **params) -> stops` (gleiche Stopps, neue Reihenfolge; Stopp = `(slot, sku, qty, order_id)`)
* Dispatching: `waehle(sim, worker, tasks, **params) -> task` (eine der angebotenen Aufgaben)
* Batching: `gruppiere(sim, orders, batch_size, **params) -> [[order_id, …], …]` (Aufträge, die nicht vorkommen, bleiben auf der Liste)

`warehousesim.integrations.ware_ops.export_all(sim, orders)` liefert die Daten im Format der Domänenklassen von
`ware_ops_algos` (Orders, Articles, Storage-Locations, Distanzmatrix, Resources) samt `IdMap`, die unsere String-IDs
in die Integer-IDs der Bibliothek übersetzt und zurück.

## Routing mit ware_ops_algos (fertig)

```yaml
strategies:
  routing: {name: ware_ops, algorithm: s_shape}   # s_shape | return | midpoint | largest_gap | nearest_neighbour | u_shape | pick_list
```

Im Dashboard erscheinen die Verfahren unter "Pick routing" als `ware_ops:s_shape` usw. (nur in der Python-3.13-Umgebung).
Unser Laufwegnetz wird auf das Raster der Bibliothek abgebildet (`integrations/ware_ops_grid.py`): `FX{a}` = vorderer
Quergang, `W{a}_{p}` = Gang a, Position p, `BX{a}` = hinterer Quergang, Hallen (IN, PACK, …) = Gang 0. Die Bibliothek
legt nur die Besuchsreihenfolge fest; die Strecken kommen aus unserer Distanzmatrix. Eine Tour beginnt und endet am
Packbereich. Kann eine Tour nicht abgebildet werden (z. B. Pick-Knoten ist kein regulärer Gangknoten, etwa nach
Löschen von Knoten), wird für sie die Nearest-Neighbor-Reihenfolge genommen (`routing.fallbacks` zählt das).
Im Test mit 600 Aufträgen (1–20 Positionen) liefen alle sieben Verfahren ohne Rückfall.

## Batching mit ware_ops_algos (fertig)

```yaml
strategies:
  release:
    name: pick_list
    batch_size: 4                      # max. Aufträge pro Tour (ein Wagenplatz je Auftrag)
    batch_method: ware_ops
    batch_params: {algorithm: seed, seed: most_positions, similarity: shared_articles}
```

`algorithm`: `fifo` | `due_date` | `random` | `seed` (mit `seed`: most_positions | fewest_positions | closest_to_depot |
random und `similarity`: shared_articles | min_distance) | `clark_wright` (mit `routing`: s_shape, return, … und
`time_limit` in s). Jede Auftragszeile wird dem nächsten Lagerplatz mit Bestand zugeordnet. Unvollständige Gruppen
verlassen die Liste erst nach `max_wait_min` bzw. zur Freigabezeit. Im Dashboard unter "Batching method" als
`ware_ops:…`. Nicht dabei: Local-Search-Batching (lange Laufzeit) und exakte Verfahren (Gurobi).

## Scheduling (Dispatching) mit ware_ops_algos (fertig)

```yaml
strategies:
  dispatching: {name: ware_ops, rule: edd}   # fifo | spt | lpt | edd | erd | ms | mdd | edd_spt ; optional time_per_pick: 15, picks_first: true
```

Wird ein Walker frei, bewertet die Prioritätsregel der Bibliothek alle offenen Pick-Touren und er nimmt die beste.
Bearbeitungszeit = geschätzte Laufzeit (Walker → Stopps → Packbereich) + `time_per_pick` je Stopp; Freigabe = Erzeugung
der Tour; Fälligkeit = früheste Fälligkeit ihrer Aufträge. Andere Aufgaben (Einlagern, Nachschub, …) laufen first come,
first served nach den Picks (`picks_first: false` = davor). Im Dashboard unter "Dispatching" als `ware_ops:<regel>`.
Die Bibliothek plant sonst Jobs auf mehrere Picker im Voraus; hier nutzen wir nur ihre Prioritätsregeln, weil die
Simulation online entscheidet.

## ware_ops_algos (https://github.com/kit-dsm/ware_ops_algos, BSD-3-Clause)

Gefunden (aus dem Quelltext gelesen, **noch nicht gegen die installierte Bibliothek getestet**):

* Item-Assignment: Greedy, NearestNeighbor, SinglePosition, MinMax, MinMin
* Batching: OrderNrFifo, Fifo, DueDate, Random, ClarkAndWright (Savings), LocalSearch (LS), Seed
* Routing: S-Shape, Return, Midpoint, LargestGap, U-Shape, NearestNeighbourhood, PickList; exakt: TSP (Gurobi),
  Ratliff-Rosenthal (+ Scattered)
* Scheduling: SPT, LPT, EDD, ERD, FIFO, MS, MDD, EDD-then-SPT
* Aufruf: `Algorithmus(...).solve(eingabe)` → Lösungsobjekt (Batching: `BatchingSolution.batches`, Routing:
  `RoutingSolution.route`, Scheduling: `SchedulingSolution.jobs`)

Zu beachten:

1. **Python 3.13 und Gurobi.** Die Bibliothek braucht Python 3.13 (`requires-python == 3.13.*`) und `gurobipy`. Eingerichtet:
   Python 3.13 (per winget) und die Umgebung `.venv313` im Projektordner mit unserem Projekt (`pip install -e .`) und
   `ware_ops_algos` 0.2.0 (aus GitHub); `gurobipy` 14 wird dabei mitinstalliert. Import der Heuristiken
   (Batching, Routing, Scheduling) funktioniert, alle 50 Tests laufen unter 3.13. Die exakten Verfahren
   (`ExactTSP…`, `RatliffRosenthal…`, `ExactCombined…`) nutzen wir nicht; sie bräuchten für größere Modelle eine
   Gurobi-Lizenz. Start in dieser Umgebung: `.\.venv313\Scripts\python.exe -m streamlit run warehousesim/ui/dashboard.py`.
2. **Layout-Annahme.** Gang-Heuristiken setzen Gänge mit Quergängen vorn und hinten voraus. Unser Laufwegnetz hat genau
   diese Struktur (siehe oben). Werden Laufwegknoten gelöscht oder eigene Knoten/Kanten ergänzt, kann der Adapter Touren
   nicht mehr abbilden und fällt auf Nearest Neighbor zurück. Die Distanzmatrix liefert `export_layout`.
3. **Nicht gelesen:** LS-/Seed-Batching-Details, die kombinierte
   Batching+Routing-Variante, `warehouse_info/`, Doku-Seite. `algo_manifest.json` existiert nicht.
   `solve(input_data)` ist bestätigt (`Algorithm.solve` → `_run`, Ergebnis mit `algo_name`).
4. **Scheduling ≠ Dispatching.** Die Scheduler der Bibliothek ordnen Jobs nach Regeln (SPT, EDD, …) für Ressourcen. Bei
   uns entspricht das `dispatching` (nächste Aufgabe je Walker) und `release_times`/`sort` (wann/was freigegeben wird).
