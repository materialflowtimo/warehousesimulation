# Palettenregal (Reihen 13 bis 20)

Zusätzlich zum kleinteiligen Shelf gibt es zwei Reihen echter **Palettenregale**: `A13` und `A14`, **links** neben den
bestehenden Regalspalten (die rechteste Spalte ist `A1`, es wird nach links hochgezählt). Je Reihe 22 Felder (`A13_1` …
`A13_22`), je Feld 5 Ebenen mit je einer Europalette (120 × 80 cm, bis 150 cm hoch) = 110 Palettenplätze je Reihe. Keine
Fächer: ein Palettenplatz = ein Artikel. Je zwei Reihen teilen sich einen Gang: `pallet_rows: 2` = `A13`+`A14` (Gang `W7`), `4` = zusätzlich `A15`+`A16` (Gang `W8`), `6` = `A17`+`A18` (`W9`), `8` = `A19`+`A20` (`W10`); jeder weitere Gang liegt links vom vorigen (880 Plätze bei 8 Reihen). Aktivieren: `layout.pallet_rows: 2…8` (Beispiel: `scenarios/plan_pallets.yaml`, im
Dashboard unter *Simulation run → 7 · Layout and pallet rack*). Nur mit `walker_only: true` (Gebäudeplan).

## Wege

* Eigene Wegachse `W7_1 … W7_22` zwischen den beiden Reihen (`A13` rechts, `A14` links der Achse), Quergänge `FX7`/`BX7`,
  verbunden mit `FX6`/`BX6` der bisherigen Achsen; jeder weitere Palettengang (`W8`, `W9`, `W10`) hängt mit seinen `FX`/`BX` am Nachbargang rechts davon. Die Palettenfelder sind – wie die Shelf-Knoten – Blätter, erreicht über
  `W7_n`.
* Der **Stapler** steht an der Station **`FK`** (Zone `forklift`) oben im Plan, auf Höhe der Wareneingangs-Halle, an `FX7`
  angebunden. Wer eine Staplerfahrt macht (Palette einlagern, Nachschub holen), läuft erst zu `FK`, fährt dann mit
  `forklift_speed` und bringt den Stapler danach zurück. Staplerzahl: `forklifts` (Standard hier 1; ein Stapler = eine
  Aufgabe zugleich). Die Koordinaten der Palettenreihen werden aus der Lage der Regalspalten erzeugt
  (`layout.pallet_axis_gap_px`, `pallet_bay_px`); die Wegstrecken kommen aus dem Plan-Maßstab. `shelf_locations.json` bleibt
  unverändert.

## Shelf oder Regal? (`strategies.storage`)

Entscheidet bei jeder Lieferung (und beim Anfangsbestand): **Shelf** = depalettieren und in Fächer, **Regal** = Palette
bleibt ganz, Stapler fährt sie auf einen freien Palettenplatz (Platzwahl: die normale Einlagerungsstrategie `putaway`). Ist das
Regal voll, wird die Palette doch depalettiert (Ereignis `rack_full`). Gefahrgut kommt nie ins Regal.

| Strategie | Regel |
|---|---|
| `shelf_only` | alles ins Shelf (Regal bleibt leer) – das bisherige Verhalten |
| `rack_only` | alles auf Palette ins Regal, das Shelf wird nur per Nachschub gefüllt |
| `overflow` | Shelf zuerst; sind die Fächer des Artikels voll (`own_places_only: false`: kein Fach frei), kommt es ins Regal |
| `cover` (`days`) | Shelf, solange es weniger als `days` Tage Bedarf hält; darüber ins Regal |
| `abc` (`rack_classes`) | Klassen in `rack_classes` (Standard `C`, Langsamdreher) ins Regal |
| `share` (`share`) | die langsamsten `share` (Standard 30 %) der Artikel leben im Regal |
| `fixed` | Artikel mit festem Platz (`putaway_mode: fixed`) ins Shelf, alle anderen ins Regal |
| `fixed_place` | **Festplatz zuerst** (Standard): Artikel mit festem Platz werden depalettiert und zu diesem Platz gebracht; hat der Platz keinen Raum mehr für die Lieferung (laufende Zulieferungen eingerechnet), geht die ganze Palette ins Regal. Artikel ohne festen Platz gehen direkt ins Palettenlager. |
| `fixed_place_split` | Wie `fixed_place`, aber passt die Lieferung nur teilweise in den festen Platz, wird geteilt: so viel wie passt wird depalettiert und zum Platz gebracht, der Rest bleibt auf der Palette und geht ins Regal (die Restpalette belegt bis dahin den Platz im Inbound-Bereich). |
| `pallet_size` (`min_fill`) | Lieferungen ab `min_fill` (Standard 50 %) eines Palettenplatzes ins Regal, kleine ins Shelf |

## Picken aus dem Regal

Hat der Artikel im Shelf nichts mehr, nimmt der Picker **einzelne Kartons** von der Palette (`pick_from_rack: true`). Das ist
ein normaler Stopp der Pick-Tour mit Zusatzzeit `times.rack_pick_base + rack_pick_level_s × (Ebene − 1)` (Ereignis
`rack_pick`, Info `level n`). `pick_from_rack: false`: das Regal ist nur Reserve für den Nachschub.

## Nachschub Regal → Shelf (`strategies.replenishment`)

Macht der **Wareneingang** (die Receiver bekommen mit Palettenregal die Aufgaben `putaway` und `replenish` dazu): Stapler
holen, zur Regalpalette, Kartons entnehmen (`times.rack_replen_s`), zum Shelf-Fach fahren, einlagern, Stapler zurück.

| Strategie | Auslöser |
|---|---|
| `none` | kein Nachschub |
| `min_days` | Shelf deckt weniger als `min_days` Tage Bedarf (bis `target_days`) |
| `on_empty` | sobald der Artikel im Shelf leer ist (volles Fach) |
| `min_fill` (`fraction`) | unter 25 % eines Fachs – auffüllen bis voll |
| `random` (`prob`) | nach einem Pick mit Wahrscheinlichkeit `prob` |
| `abc_days` (`days`) | Reichweite nach ABC-Klasse (A 3, B 2, C 1 Tag) |
| `scan` (`interval_min`) | wie `min_days`, aber nicht nach jedem Pick, sondern als Runde über alle Artikel alle x Minuten |

Die Menge richtet sich nach dem größten freien Shelf-Platz des Artikels (höchstens ein `shelf_chunk_volume`). Ein Nachschub,
für den kein Platz frei ist, wird gar nicht erst angelegt.

## Auswertung / 2D-Ansicht

Neue Ereignisse: `rack_pick`, `rack_full`. Die Palettenplätze erscheinen in der 2D-Ansicht als Rechtecke je Ebene (Füllung
nach Belegung), `FK` als Station. Ein Beispiel-Vergleich: *Simulation run → 3 · Strategies*: mehrere Werte bei „Inbound:
Shelf or pallet rack“ und „Replenishment“ wählen und in die Warteschlange legen; Ergebnisse unter *KPIs → Compare runs*.

Hinweise: Im Plan hat das Shelf kaum Platz für alle Artikel – das Regal (220 Plätze, ein Artikel je Platz) bildet nur einen
Teil des Sortiments ab; `workload.skus` und `initial_fill` entsprechend wählen.
