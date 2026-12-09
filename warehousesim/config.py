"""Scenario files: defaults live in scenarios/*.yaml; the dashboard can override them on the fly."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from .scenarios import Scenario, merge_dicts

SCENARIO_DIR = Path(__file__).resolve().parents[1] / "scenarios"

COMMENTS = {
    "name": "Name of the scenario", "seed": "Random seed (same seed = same data and random numbers)",
    "drain_days": "Extra days after the last arrival so that open orders can finish",
    "docks": "Unloading docks at goods receiving", "pack_stations": "Pack stations (limited)",
    "aisle_capacity": "People allowed to work in one aisle at the same time (0 = unlimited)",
    "forklifts": "Number of forklifts (vehicles)", "forklift_speed": "Driving speed with forklift [m/s]",
    "trolleys": "Trolleys for team picks of heavy parts", "gitterboxen": "Gitterboxen (wire-mesh boxes) for production orders",
    "gb_volume": "Volume per Gitterbox [litres]",
    "heavy_kg": "Parts at or above this weight [kg] are picked by two people with a trolley",
    "shelf_chunk_volume": "Depalletized goods go to the Shelf in portions of this size [litres]",
    "forward_cover_days": "Depalletize only while the Shelf holds less than x days of demand; otherwise the pallet goes to the Racking",
    "return_restock_prob": "Share of returns that are put back into stock",
    "days": "Simulated days", "orders": "Orders in total", "skus": "Number of articles",
    "open_hour": "Orders arrive from [hour]", "close_hour": "Orders arrive until [hour]",
    "cutoff_hour": "Daily shipping (carrier departure) at [hour]",
    "order_before_cutoff_h": "Orders arriving later than cut-off minus x hours ship the next day",
    "return_rate": "Share of order lines that are returned",
    "initial_cover_days": "Initial stock covers this many days of demand",
    "max_hu_volume": "Largest handling unit [litres]", "oversize_share": "Share of oversize articles (own storage area)",
    "aisles": "Number of aisles", "positions": "Positions (nodes) per aisle",
    "aisle_spacing": "Distance between aisles [m]", "position_spacing": "Distance between positions in an aisle [m]",
    "slot_types": "Volume per slot type [litres]", "slot_dims": "Dimensions per slot type [cm, length/width/height]",
    "racking_aisles": "The first n aisles are Racking (large racks, forklift + driver)",
    "racking_slots_per_node": "Pallet positions per position in the Racking",
    "shelf_slots_per_node": "Shelf slots (small, manual) per position and type",
    "prod_distance": "Distance from the Gitterbox staging area to production [m]",
    "racking_share": "Share of articles that go unopened on the pallet into the Racking",
    "production_share": "Share of orders that are production orders (Gitterboxen)",
    "production_lead_h": "Production orders are due this many hours after arrival",
    "production_qty_mean": "Production orders: mean units per line",
    "pick_racking_base": "Racking pick with forklift: base time", "pick_racking_per_unit": "Racking pick per unit",
    "pick_heavy_per_unit": "Lifting a heavy part together, per unit",
    "depal_base": "Depalletizing: base time per pallet", "depal_per_unit": "Depalletizing per unit",
    "shelf_store": "Storing on the Shelf (manual)", "deliver_handover": "Handing the Gitterboxen over to production",
    "hazmat_aisles": "The last n aisles are hazmat aisles",
    "oversize_nodes": "Positions in the oversize area", "oversize_places_per_node": "Floor places per position",
    "oversize_volume": "Volume per oversize place [litres]", "oversize_dims": "Dimensions per oversize place [cm]",
    "building_plan": "Use the building floor plan (fixed 12 columns x 22 positions) instead of a generated grid",
    "plan_location_map": "Node coordinates on the floor plan (JSON)",
    "unload_hu": "Times in seconds (mean): unloading per handling unit",
    "putaway_pickup": "Pick-up during putaway", "putaway_store": "Storing during putaway",
    "pick_base": "Pick per line (base time)", "pick_per_unit": "Pick per unit", "pack_base": "Packing (base time)",
    "pack_per_line": "Packing per line", "pack_drop": "Drop-off at the pack station", "return_inspect": "Inspecting a return",
    "pick_oversize": "Oversize pick per unit", "pack_oversize": "Extra packing time per oversize line",
    "noise": "Spread of the times (lognormal, sigma)",
    "role": "Role", "count": "Number of people", "skills": "Task kinds: pick, pack, putaway, return_check, depalletize, putaway_shelf",
    "speed": "Walking speed [m/s]", "start": "Start position", "shift": "Shift [from, to] in hours",
    "putaway": "Putaway: random | nearest | same_sku | abc | full_turnover | full_turnover_dynamic",
    "dispatching": "Dispatching: fifo | nearest | edd | downstream_first | zone",
    "release": "Release: immediate | {name: wave, interval_min: 60} | {name: batch, interval_min: 15, max_orders: 4}",
    "routing": "Pick routing: as_given | nearest_neighbor | s_shape", "replenishment": "Replenishment: none | min_days",
    "forklift_mtbf_h": "Disruption: a forklift breaks down every x hours on average (0 = off)",
    "forklift_mttr_h": "Repair time [h]", "absence_prob": "Disruption: absence per person and day (0–1)",
    "surge_day": "Disruption: day with a demand surge (-1 = off)", "surge_factor": "Factor of the demand surge",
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
        raise ValueError("Overrides must be a YAML mapping (key: value)")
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
    p.write_text(f"# Saved from the dashboard. With `extends: <file>.yaml` you can also store only the changes.\n"
                 + dump_yaml(sc))
    return p
