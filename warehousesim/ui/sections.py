"""Titles of the sections in 'Simulation run' - one place, so that cross references never go out of date."""
SECTIONS = {
    "workload": "1 · Workload (what has to be done)",
    "staff": "2 · Staff and resources",
    "strategies": "3 · Strategies (how work is organised)",
    "goods": "4 · Goods receipt (trucks, unloading, depalletizing)",
    "picking": "5 · Picking and handling at the shelf (phases)",
    "packing": "6 · Packing (phases)",
    "layout": "7 · Layout and pallet rack",
    "disruptions": "8 · Disruptions (absence, breakdowns, demand surge)",
    "stock": "9 · Initial stock of the shelves",
    "advanced": "10 · Advanced (YAML overrides, save as settings file)",
}


def ref(key: str) -> str:
    """Short reference, e.g. '7 · Layout and pallet rack'."""
    return SECTIONS[key].split(" (")[0]
