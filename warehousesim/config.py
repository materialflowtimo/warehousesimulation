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
    "forklifts": "Anzahl Stapler (Geräte)", "forklift_speed": "Fahrgeschwindigkeit mit Stapler [m/s]",
    "trolleys": "Trolleys für Team-Picks schwerer Teile", "gitterboxen": "Gitterboxen für Produktionsaufträge",
    "gb_volume": "Volumen je Gitterbox [Liter]",
    "heavy_kg": "Teile ab diesem Gewicht [kg] werden zu zweit mit Trolley gepickt",
    "shelf_chunk_volume": "Depalettierte Ware geht in Portionen dieser Größe [Liter] ins Shelf",
    "forward_cover_days": "Depalettieren nur, solange das Shelf weniger als x Tage Bedarf hält; sonst Palette ins Racking",
    "return_restock_prob": "Anteil der Retouren, die wieder eingelagert werden",
    "days": "Simulierte Tage", "orders": "Aufträge insgesamt", "skus": "Anzahl Artikel",
    "open_hour": "Auftragseingang ab [Uhr]", "close_hour": "Auftragseingang bis [Uhr]",
    "cutoff_hour": "Versand (Carrier-Abfahrt) täglich um [Uhr]",
    "order_before_cutoff_h": "Aufträge später als Cut-off minus x Stunden gehen erst am Folgetag raus",
    "return_rate": "Anteil der Auftragspositionen, die zurückkommen",
    "initial_cover_days": "Anfangsbestand deckt so viele Tage Nachfrage",
    "max_hu_volume": "Größte Ladeeinheit [Liter]", "oversize_share": "Anteil übergroßer Artikel (eigener Bereich)",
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
    "putaway": "Einlagerung: random | nearest | same_sku | abc | full_turnover | full_turnover_dynamic",
    "dispatching": "Dispatching: fifo | nearest | edd | downstream_first | zone",
    "release": "Freigabe: immediate | {name: wave, interval_min: 60} | {name: batch, interval_min: 15, max_orders: 4}",
    "routing": "Pick-Routing: as_given | nearest_neighbor | s_shape", "replenishment": "Nachschub: none | min_days",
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
    p.write_text(f"# Gespeichert aus dem Dashboard. Mit `extends: <datei>.yaml` kannst du auch nur Änderungen ablegen.\n"
                 + dump_yaml(sc))
    return p
