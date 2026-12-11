"""Scenario files: defaults live in scenarios/*.yaml; the dashboard can override them on the fly."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from .scenarios import Scenario, merge_dicts

SCENARIO_DIR = Path(__file__).resolve().parents[1] / "scenarios"

COMMENTS = {
    "name": "Name des Szenarios", "seed": "Zufalls-Seed (gleicher Seed = gleiche Daten und Zufallszahlen)",
    "drain_days": "Nachlauftage nach der letzten Ankunft, damit Aufträge fertig werden",
    "docks": "Entladetore im Wareneingang", "pack_stations": "Packplätze (begrenzt)",
    "aisle_capacity": "Personen, die gleichzeitig in einem Gang arbeiten dürfen (0 = unbegrenzt)",
    "walker_only": "Nur Walker: Wareneingang-Walker lagern ins Shelf ein, Warenausgang-Walker picken (kein Stapler, Racking, Packschritt)",
    "compartment_slots": "Shelf-Nodes haben je Fach (Compartment) des Node-Typs einen Lagerplatz mit genau einer SKU",
    "forklifts": "Anzahl Stapler (Geräte)", "forklift_speed": "Fahrgeschwindigkeit mit Stapler [m/s]",
    "trolleys": "Trolleys (Team-Picks schwerer Teile; nur Walker: Touren mit mindestens einem schweren Artikel laufen mit Trolley, sonst mit Bin)", "bin_volume_l": "Nur Walker: Fassungsvermögen einer Bin-Tour [l] (begrenzt den Batch)", "bin_kg": "Nur Walker: Tragkraft einer Bin-Tour [kg]", "trolley_volume_l": "Nur Walker: Fassungsvermögen einer Trolley-Tour [l]", "trolley_kg": "Nur Walker: Tragkraft einer Trolley-Tour [kg]", "unpack_base": "Artikel 'unpack' (aus dem Karton nehmen, Label ist drauf): Sekunden je Position", "unpack_per_unit": "… je Stück", "repack_base": "Artikel 'repack' (aus dem Karton nehmen, neu verpacken, umetikettieren): Sekunden je Position", "repack_per_unit": "… je Stück", "pack_by_steps": "Packen als Liste von Phasen (times.pack_steps: Sekunden je Auftrag und je Position, optional mit Laufweg). Nur Walker: der Picker packt nach der Abgabe selbst; sonst: Dauer der Packaufgabe = Summe der Phasen", "pack_steps": "Packphasen: name, seconds (je Auftrag), per_unit (je Auftragsposition), walk_to (Knoten, z. B. PACK/OUT)", "merge_stops": "Mehrere Positionen einer Tour am selben Regalplatz in einem Stopp erledigen: Phasen mit scope first/last (z. B. Beutel öffnen/schließen, Fach finden) nur einmal", "log_steps": "Jeden Handling-/Pick-Schritt protokollieren (Hover-Text in der 2D-Ansicht). Aus = ca. 30 % weniger Ereignisse, Ergebnisse unverändert", "direct_pick_steps": "Eigene Pick-Phasen für Artikel 'direct' (leer/null = allgemeine pick_steps)", "unpack_pick_steps": "Eigene Pick-Phasen für Artikel 'unpack' (null = pick_steps)", "repack_pick_steps": "Eigene Pick-Phasen für Artikel 'repack' (null = pick_steps)", "direct_steps": "Optionale Handling-Phasen für Artikel 'direct' (leer = Artikel wird nur genommen)", "direct_base": "direct: Sekunden je Position (Summe der Phasen)", "direct_per_unit": "direct: Sekunden je Stück", "direct_noise": "Streuung der direct-Zeit (relativ)", "direct_dist": "Verteilung der direct-Zeit: lognormal oder normal", "unpack_noise": "Streuung der unpack-Zeit (relativ; lognormal: sigma, normal: Standardabweichung/Mittelwert)", "repack_noise": "Streuung der repack-Zeit (relativ)", "unpack_dist": "Verteilung der unpack-Zeit: lognormal oder normal (bei 10 % des Mittelwerts abgeschnitten)", "repack_dist": "Verteilung der repack-Zeit: lognormal oder normal", "unpack_share": "Anteil der Artikel, die aus dem Karton genommen werden müssen (Label drauf)", "repack_share": "Anteil der Artikel, die umverpackt und umetikettiert werden müssen (z. B. Schrauben)", "trolley_speed_factor": "Nur Walker: Gehgeschwindigkeit mit Trolley relativ zum Gehen mit Bin (1 = gleich)", "gitterboxen": "Gitterboxen für Produktionsaufträge",
    "gb_volume": "Volumen je Gitterbox [Liter]",
    "heavy_kg": "Teile ab diesem Gewicht [kg] werden zu zweit mit Trolley gepickt",
    "shelf_chunk_volume": "Depalettierte Ware geht in Portionen dieser Größe [Liter] ins Shelf",
    "inbound": "Wareneingang per LKW (trucks, source, trucks_per_day, hours, truck_list, truck_file, buffer_pallets)", "trucks": "LKW-Anlieferung: LKW dockt am Tor an, ein Receiver entlädt ihn mit dem Stapler Palette für Palette in den Inbound-Bereich (aus = Lieferungen erscheinen einfach am IN)", "buffer_pallets": "Paletten, die gleichzeitig in den Inbound-Bereich passen (voll = LKW wartet am Tor)", "truck_list": "LKW-Liste: je LKW id, day, hour und lines (sku, pallets, units_per_pallet)", "truck_file": "CSV mit truck_id, day, hour, sku, pallets, units_per_pallet", "trucks_per_day": "source deliveries: LKWs je Liefertag", "hours": "source deliveries: Ankunftsstunde des 1., 2., ... LKW eines Tages", "unload_steps": "Phasen beim Entladen eines LKW (Sekunden je Palette; scope first/last = einmal je LKW)", "depal_steps": "Phasen beim Depalettieren einer Palette (Sekunden je Palette + je Einheit)", "pallet_rows": "Palettenregal-Reihen (0..8): A13, A14, A15 ... links der Regalspalten, je zwei Reihen teilen einen Gang (Wegachsen W7, W8, ...), Staplerstation FK oben. Nur mit walker_only", "pallet_positions": "Regalfelder je Palettenreihe", "pallet_levels": "Palettenplätze übereinander je Feld (Ebene 1 = Boden)", "pallet_dims_cm": "Nutzmaß eines Palettenplatzes [cm] (Europalette 120 x 80 + Ladehöhe)", "pallet_axis_gap_px": "Plan: Abstand der Palettenachse zur linkesten Regalspalte [Pixel]", "pallet_aisle_gap_px": "Plan: Zusatzabstand zwischen zwei Palettengängen [Pixel]", "pallet_bay_px": "Plan: Abstand einer Palettenreihe zu ihrer Achse [Pixel]", "pick_from_rack": "Palettenregal: Picker dürfen einzelne Kartons aus Regalpaletten nehmen (aus = Regal nur Reserve für den Nachschub)", "rack_pick_base": "Karton aus dem Palettenregal: Zusatzzeit je Stopp [s]", "rack_pick_level_s": "… zusätzlich je Ebene über dem Boden [s]", "rack_replen_s": "Nachschub aus dem Palettenregal: Palette öffnen, Kartons entnehmen [s]", "storage": "Wareneingang bei Palettenregal: shelf_only | rack_only | overflow | cover | abc | share | fixed | fixed_place | fixed_place_split | pallet_size",
    "forward_cover_days": "Depalettieren nur, solange das Shelf weniger als x Tage Bedarf hält; sonst Palette ins Racking",
    "return_restock_prob": "Anteil der Retouren, die wieder eingelagert werden",
    "days": "Simulierte Tage", "orders": "Aufträge insgesamt", "skus": "Anzahl Artikel",
    "open_hour": "Auftragseingang ab [Uhr]", "close_hour": "Auftragseingang bis [Uhr]",
    "cutoff_hour": "Versand (Carrier-Abfahrt) täglich um [Uhr]",
    "order_before_cutoff_h": "Aufträge später als Cut-off minus x Stunden gehen erst am Folgetag raus",
    "return_rate": "Anteil der Auftragspositionen, die zurückkommen",
    "initial_cover_days": "Anfangsbestand deckt so viele Tage Nachfrage",
    "max_hu_volume": "Größte Ladeeinheit [Liter]", "oversize_share": "Anteil übergroßer Artikel (eigener Bereich)",
    "lines_min": "Auftragspositionen je Auftrag: Minimum", "lines_max": "Auftragspositionen je Auftrag: Maximum",
    "lines_mean": "Mittlere Positionen je Auftrag (bei Poisson)", "lines_dist": "Verteilung der Positionen: poisson | uniform",
    "qty_min": "Stück je Position: Minimum", "qty_max": "Stück je Position: Maximum (gleicher Artikel)",
    "qty_mean": "Mittlere Stückzahl je Position (bei Poisson)", "qty_dist": "Verteilung der Stückzahl: poisson | uniform",
    "aisles": "Anzahl Gänge", "positions": "Positionen (Knoten) je Gang",
    "aisle_spacing": "Abstand der Gänge [m]", "position_spacing": "Abstand der Positionen im Gang [m]",
    "slot_types": "Volumen je Platztyp [Liter]", "slot_dims": "Maße je Platztyp [cm, Länge/Breite/Höhe]",
    "racking_aisles": "Die ersten n Gänge sind Racking (große Regale, Stapler + Fahrer)",
    "racking_slots_per_bay": "Palettenplätze je Racking-Fach (Bay)",
    "shelf_slots_per_bay": "Shelf-Plätze (klein, manuell) je Fach und Typ",
    "bay_sides": "Fächer je Wegpunkt: 2 = links und rechts vom Gang, 1 = nur eine Seite",
    "bay_offset": "Abstand Fach zum Weg [m] (Greifweg)",
    "access_span": "Ein Fach ist vom Wegpunkt davor und so vielen Nachbarpunkten je Seite erreichbar (0 = nur direkt davor)",
    "prod_distance": "Weg von der Gitterbox-Bereitstellung zur Produktion [m]",
    "racking_share": "Anteil Artikel, die als Palette ungeöffnet ins Racking gehen",
    "production_share": "Anteil der Aufträge, die Produktionsaufträge (Gitterboxen) sind",
    "urgent_share": "Anteil dringender Aufträge: Deadline heute zum Cut-off (0 = aus)",
    "urgent_min_lead_h": "dringende Aufträge sind spätestens so viele Stunden nach Eingang fällig",
    "relaxed_share": "Anteil unkritischer Aufträge: Deadline erst später (0 = aus)",
    "relaxed_days": "unkritische Aufträge sind so viele Tage später fällig als normal (z. B. 2 = übermorgen)",
    "production_lead_h": "Produktionsaufträge sind so viele Stunden nach Eingang fällig",
    "production_qty_mean": "Produktionsaufträge: mittlere Stückzahl je Position",
    "pick_racking_base": "Racking-Pick mit Stapler: Grundzeit", "pick_racking_per_unit": "Racking-Pick je Stück",
    "pick_heavy_per_unit": "Schweres Teil zu zweit aufladen je Stück",
    "depal_base": "Depalettieren: Grundzeit je Palette", "depal_per_unit": "Depalettieren je Stück",
    "shelf_store": "Ablegen im Shelf (manuell)", "deliver_handover": "Übergabe der Gitterboxen an die Produktion",
    "hazmat_aisles": "Die letzten n Gänge sind Gefahrgut-Gänge",
    "oversize_nodes": "Positionen im Übergrößen-Bereich", "oversize_places_per_node": "Bodenplätze je Position",
    "oversize_volume": "Volumen je Übergrößen-Platz [Liter]", "oversize_dims": "Maße je Übergrößen-Platz [cm]",
    "unload_hu": "Zeiten in Sekunden (Mittelwert): Entladen je Ladeeinheit",
    "putaway_pickup": "Aufnehmen beim Einlagern", "putaway_store": "Ablegen beim Einlagern",
    "pick_base": "Pick je Position (Grundzeit)", "pick_per_unit": "Pick je Stück", "pack_base": "Packen (Grundzeit)",
    "pack_per_line": "Packen je Position", "pack_drop": "Abgabe am Packplatz", "return_inspect": "Retoure prüfen",
    "pick_oversize": "Übergröße picken je Stück", "pack_oversize": "Zusatz-Packzeit je Übergrößen-Position",
    "noise": "Streuung der Zeiten (lognormal, sigma)",
    "role": "Rolle", "count": "Anzahl Personen", "skills": "Aufgabenarten: pick, pack, putaway, return_check, depalletize, putaway_shelf",
    "speed": "Gehgeschwindigkeit [m/s]", "start": "Startposition", "shift": "Schicht [von, bis] in Uhr",
    "putaway": "Einlagerung der chaotisch gelagerten Artikel: random | nearest | same_sku | abc | full_turnover | full_turnover_dynamic | fill_existing | best_fit | balance_aisles | nearest_to_pack | heavy_near_pack (Artikel mit festem Lagerplatz gehen immer dorthin)", "initial_stock": "Anfangsbestand der Regale: demand (aus der Bestandstabelle) | file (Datei: je Fach SKU + Menge) | random (zufällig aus Füllgrad + ABC-Verteilung)", "initial_stock_file": "Datei für initial_stock: file (CSV: location, sku, qty; location = Fach z. B. A5_3-2)", "initial_fill": "Zufälliger Start: Anteil der belegten Regalfächer (Lagerfüllgrad)", "initial_abc_share": "Zufälliger Start: Aufteilung der belegten Fächer auf die ABC-Klassen", "initial_slot_fill_min": "Zufälliger Start: jedes belegte Fach wird zufällig zu mindestens diesem Anteil gefüllt", "article_table": "CSV mit von Hand geänderten Artikeleinstellungen (Lagerplatz fest/chaotisch, fester Platz, Handling) – wird im Dashboard unter Parameters > Articles gepflegt", "fixed_share": "Anteil der Artikel mit festem Lagerplatz (Rest: chaotische Einlagerung)", "fixed_full": "Fester Platz voll: chaotic (anderer freier Platz) | block (Einlagerung blockiert)",
    "dispatching": "Dispatching: fifo | nearest | edd | downstream_first | zone",
    "release": "Freigabe: immediate | {name: wave, interval_min: 60} | {name: batch, interval_min: 15, max_orders: 4} | {name: pick_list, batch_size: 1, batch_method: fcfs|aisle_overlap|due_date, sort: fcfs|due_date, max_wait_min: 30, release_times: [8, 11], cart_volume: 0, batch_params: {}}  (batch_method auch: ware_ops, siehe docs/external_algorithms.md)",
    "routing": "Pick-Routing: as_given | nearest_neighbor | s_shape", "replenishment": "Nachschub: none | min_days | on_empty | min_fill | random | abc_days | scan",
    "forklift_mtbf_h": "Störung: Stapler fällt im Mittel alle x Stunden aus (0 = aus)",
    "forklift_mttr_h": "Reparaturdauer [h]", "absence_prob": "Störung: Abwesenheit je Person und Tag (0–1)",
    "surge_day": "Störung: Tag mit Nachfragespitze (-1 = aus)", "surge_factor": "Faktor der Nachfragespitze",
}


class _Dumper(yaml.SafeDumper):
    """Block style for mappings, flow style `[a, b]` for short lists of scalars."""


def _list(dumper, data):
    flow = all(isinstance(x, (int, float, str, bool)) for x in data)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=flow)


_Dumper.add_representer(list, _list)


def dump_yaml(sc: Scenario, comments: bool = True) -> str:
    text = yaml.dump(sc.model_dump(mode="json"), Dumper=_Dumper, sort_keys=False, default_flow_style=False,
                     width=1000, allow_unicode=True)
    if not comments:
        return text
    out = []
    for line in text.splitlines():
        m = re.match(r"^(\s*(?:- )?)([A-Za-z_]+):(\s.*)?$", line)
        if m and m.group(2) in COMMENTS and m.group(3) and m.group(3).strip():
            line = f"{line}  # {COMMENTS[m.group(2)]}"
        elif m and m.group(2) in COMMENTS and not (m.group(3) or "").strip():
            out.append(f"{m.group(1).replace('- ', '  ')}# {COMMENTS[m.group(2)]}")
        out.append(line)
    return "\n".join(out) + "\n"


def apply_overrides(sc: Scenario, yaml_text: str) -> Scenario:
    """Deep-merge a (partial) YAML text onto a scenario. Raises on invalid keys/values."""
    over = yaml.safe_load(yaml_text) if yaml_text.strip() else {}
    if not over:
        return sc
    if not isinstance(over, dict):
        raise ValueError("Überschreibungen müssen ein YAML-Objekt sein (Schlüssel: Wert)")
    over.pop("extends", None)
    return Scenario.model_validate(merge_dicts(sc.model_dump(mode="json"), over))


def crew_from(sc: Scenario) -> tuple[int, int, int, int]:
    """(pickers, drivers, packers, receivers) per shift: size of the first group of each role."""
    first = {}
    for g in sc.workers:
        first.setdefault(g.role, g.count)
    return first.get("picker", 0), first.get("driver", 0), first.get("packer", 0), first.get("receiver", 0)


def list_scenarios() -> list[str]:
    return sorted(p.stem for p in SCENARIO_DIR.glob("*.yaml"))


def save_scenario(sc: Scenario, name: str) -> Path:
    name = re.sub(r"[^A-Za-z0-9_\-]", "_", name.strip()) or "scenario"
    p = SCENARIO_DIR / f"{name}.yaml"
    sc = sc.model_copy(deep=True)
    sc.name = name
    p.write_text("# Gespeichert aus dem Dashboard. Mit `extends: <datei>.yaml` kannst du auch nur Änderungen ablegen.\n"
                 + dump_yaml(sc))
    return p
