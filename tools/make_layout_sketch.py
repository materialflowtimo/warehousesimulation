"""Draw a simple floor-plan sketch that fits the node coordinates in assets/shelf_locations.json
(pixel coordinates, origin bottom-left, 3370 x 2384). Output: assets/warehouse_layout_sketch.{png,pdf}.
Usage: python tools/make_layout_sketch.py"""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

ROOT = Path(__file__).resolve().parents[1]
W, H = 3370, 2384
d = json.loads((ROOT / "assets" / "shelf_locations.json").read_text())
shelf, walk, zone = d["shelf_locations"], d["walking_locations"], d["zone_locations"]

fig = plt.figure(figsize=(W / 200, H / 200), dpi=200)
ax = fig.add_axes([0, 0, 1, 1])
ax.set_xlim(0, W)
ax.set_ylim(0, H)
ax.set_aspect("equal")
ax.axis("off")
ink, light = "#1d3557", "#a8c0d8"

mpp = d.get("plan_metres_per_pixel", 0.0286)
sx = [p[0] for p in shelf.values()]
sy = [p[1] for p in shelf.values()]
# hall: shelf block plus an inbound band (north) and an outbound band (south); production hall to the east
hx0, hx1 = min(sx) - 420, max(sx) + 330
hy0, hy1 = zone["OUT"][1] - 150, zone["IN"][1] + 150
ax.add_patch(Rectangle((hx0, hy0), hx1 - hx0, hy1 - hy0, fc="#f7fafc", ec=ink, lw=3))
ax.add_patch(Rectangle((hx1, hy0), 780, 760, fc="#f2f2f2", ec=ink, lw=2, ls="--"))
ax.text(hx1 + 390, hy0 + 700, "PRODUCTION HALL\n(outside the warehouse model)", ha="center", va="top", fontsize=8, color="#666")
ax.add_patch(Rectangle((hx0, zone["IN"][1] - 110), hx1 - hx0, hy1 - zone["IN"][1] + 110, fc="#fff8e1", ec=ink, lw=1, alpha=.8))
ax.add_patch(Rectangle((hx0, hy0), hx1 - hx0, zone["PACK"][1] - hy0 + 120, fc="#e8f5e9", ec=ink, lw=1, alpha=.8))
ax.text(hx0 + 30, hy1 - 20, "INBOUND  (goods receipt, depalletizing)", va="top", fontsize=8, color=ink)
ax.text(hx0 + 30, hy0 + 20, "PACKING / OUTBOUND / GITTERBOX STAGING", va="bottom", fontsize=8, color=ink)
ax.text(hx0 + 30, (hy0 + hy1) / 2, "STORAGE:  RACKING (dark)  +  SHELF (light)", rotation=90, va="center", fontsize=8, color=ink)
for name, (zx, zy) in zone.items():
    ax.add_patch(Rectangle((zx - 28, zy - 28), 56, 56, fc="#ffd54f", ec=ink, lw=1.5, zorder=3))
    ax.text(zx, zy - 40, {"IN": "IN", "PACK": "PACK", "OUT": "OUT", "RET": "RETURNS",
                           "GB": "GITTERBOX", "PROD": "PROD"}.get(name, name),
            ha="center", va="top", fontsize=6, color=ink, zorder=4)
for zx, zy0, lbl in ((zone["IN"][0], hy1, "DOCK IN"), (zone["RET"][0], hy1, "DOCK RET"), (zone["OUT"][0], hy0, "DOCK OUT")):
    ax.add_patch(Rectangle((zx - 40, zy0 - 12), 80, 24, fc="white", ec=ink, lw=2, zorder=3))
    ax.text(zx + 50, zy0 + (22 if zy0 == hy1 else -22), lbl, fontsize=5.5, color=ink, va="center")
# scale bar (20 m) and title block
bx, by, bl = 150, 150, 20 / mpp
ax.plot([bx, bx + bl], [by, by], "-", lw=3, color=ink)
ax.text(bx + bl / 2, by + 25, "20 m", ha="center", fontsize=8, color=ink)
ax.text(150, H - 120, "WAREHOUSE SKETCH  -  generic layout fitted to assets/shelf_locations.json  (not to scale of a real building)",
        fontsize=10, color=ink, va="top")
ax.text(150, H - 200, "dark bays = Racking (pallets, forklift)   light bays = Shelf (manual)   dashed = walking aisles   "
        "yellow = zone nodes", fontsize=8, color=ink, va="top")

# walking aisles (dashed centre lines) and cross aisles
for name, (px, py) in walk.items():
    ax.plot(px, py, ".", ms=1.5, color=light)
cols = {}
for name, (px, py) in walk.items():
    if name.startswith("W"):
        cols.setdefault(name.split("_")[0], []).append((px, py))
for pts in cols.values():
    pts.sort(key=lambda p: p[1])
    ax.plot([p[0] for p in pts], [p[1] for p in pts], "--", lw=1, color=light)
for pref in ("FX", "BX"):
    pts = sorted([p for n, p in walk.items() if n.startswith(pref)])
    ax.plot([p[0] for p in pts], [p[1] for p in pts], "-", lw=2, color=light)

# shelf bays: one rectangle per bay; racking columns (A1-A4) darker
racking_cols = {1, 2, 3, 4}
for name, (px, py) in shelf.items():
    col = int(name[1:].split("_")[0])
    ax.add_patch(Rectangle((px - 11, py - 9), 22, 18, fc="#9fb7d1" if col in racking_cols else "#dfe9f3",
                           ec=ink, lw=0.5))
out = ROOT / "assets"
fig.savefig(out / "warehouse_layout_sketch.png", dpi=100)
fig.savefig(out / "warehouse_layout_sketch.pdf")
print("written", out / "warehouse_layout_sketch.png")
