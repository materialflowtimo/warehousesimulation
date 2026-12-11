"""Process flowchart: where which strategy decides and which time phases apply.
Drawn by a small self-written layout (cards on a grid, swimlanes, elbow arrows) in the browser - no external library,
works offline, zoom with the mouse wheel and move by dragging."""
from __future__ import annotations

import json

from .sections import ref

LANES = [("1 · Goods receipt and storage", "#e6f4ea", [0, 1, 2]), ("2 · Orders, picking and packing", "#fce8e6", [3])]


def _sec(x: float) -> str:
    return f"{x:.0f} s" if abs(x - round(x)) < 0.05 else f"{x:.1f} s"


def _phase_lines(steps, per="pallet", unit="unit") -> list[list[str]]:
    out = []
    for s in steps:
        r = _sec(s.seconds) if s.seconds or not s.per_unit else ""
        if s.per_unit:
            r = (r + " + " if r else "") + f"{_sec(s.per_unit)}/{unit}"
        out.append([s.name + (" · once per truck" if getattr(s, "scope", "line") != "line" else ""), r])
    return out


def _sum(steps, per, unit="unit") -> str:
    if not steps:
        return "no phases defined"
    s, u = sum(x.seconds for x in steps), sum(x.per_unit for x in steps)
    return f"{len(steps)} phases · {_sec(s)} per {per}" + (f" + {_sec(u)} per {unit}" if u else "")


def flow_spec(sc, choices: dict, release_labels, n_variants: int | None = None) -> dict:
    """sc: scenario; choices: strategy category -> selected labels; release_labels: selected order-release options."""
    t, ib = sc.times, sc.inbound
    rack = sc.layout.pallet_rows > 0
    off = 0 if ib.trucks else -3                                   # without trucks the receipt lane starts at the inbound area
    cards: list[dict] = []
    arrows: list[dict] = []

    def card(id_, kind, col, row, title, meta="", lines=(), chips=None, note="", dim=False, span=False):
        cards.append(dict(id=id_, kind=kind, col=col, row=row, title=title, meta=meta, lines=[list(x) for x in lines],
                          chips=list(chips) if chips is not None else None, note=note, dim=dim, span=span))

    def arrow(a, b, sa="r", sb="l", label="", dashed=False):
        arrows.append(dict(a=a, b=b, sa=sa, sb=sb, label=label, dashed=dashed))

    # ---- lane 1: goods receipt and storage
    if ib.trucks:
        n_tr = len(ib.truck_list) if ib.source == "list" else ib.trucks_per_day
        card("truck", "step", 0, 0, "Truck arrives", f"{n_tr} truck(s)" + (" per day" if ib.source == "deliveries" else "") + f" · plan: {ib.source}")
        card("gate", "step", 1, 0, "Gate", f"{sc.docks} gate(s)", note="the truck waits while all gates are busy")
        card("unload", "step", 2, 0, "Unload with the forklift", _sum(t.unload_steps, "pallet"), _phase_lines(t.unload_steps),
             note="receiver fetches the forklift at FK · one pallet at a time")
        card("inb", "store", 3, 0, "Inbound area (IN)", f"room for {ib.buffer_pallets} pallets", note="the truck waits while it is full")
        arrow("truck", "gate"); arrow("gate", "unload"); arrow("unload", "inb")
    else:
        card("inb", "store", 0, 0, "Delivery appears at IN", note=f"trucks are off ({ref('goods')})")
    card("storage", "decision", 4 + off, 0, "Depalletize or keep the pallet?", "Shelf (depalletize) or pallet rack",
         chips=choices.get("storage", []), note="" if rack else f"only with a pallet rack ({ref('layout')}); now everything is depalletized", dim=not rack)
    card("rack", "store", 5 + off, 0, "Pallet rack", f"{sc.layout.pallet_rows} rows · {sc.layout.pallet_levels} levels" if rack else "off",
         note="pallet stays whole · forklift from FK" if rack else f"set pallet rows in {ref('layout')}", dim=not rack)
    card("depal", "step", 4 + off, 1, "Depalletize", _sum(t.depal_steps, "pallet"), _phase_lines(t.depal_steps, "pallet", "unit"),
         note="then the cartons are carried to the shelf in portions")
    card("putaway", "decision", 3 + off, 1, "Which shelf place?", "Putaway of the cartons", chips=choices.get("putaway", []))
    card("replen", "decision", 5 + off, 1, "When to replenish?", "rack → shelf", chips=choices.get("replenishment", []), dim=not rack,
         note="" if rack else "only with a pallet rack")
    card("shelf", "store", 3 + off, 2, "Shelf (small compartments)", "picking stock")
    card("carry", "step", 5 + off, 2, "Replenish: open pallet, carry cartons", "forklift trip + open the pallet",
         [["open the pallet, take the cartons", _sec(t.rack_replen_s)]], dim=not rack)
    arrow("inb", "storage")
    arrow("storage", "depal", "b", "t", "Shelf")
    arrow("storage", "rack", "r", "l", "rack")
    arrow("depal", "putaway", "l", "r")
    arrow("putaway", "shelf", "b", "t")
    arrow("rack", "replen", "b", "t", dashed=True)
    arrow("replen", "carry", "b", "t", dashed=True)
    arrow("carry", "shelf", "l", "r", dashed=True)

    # ---- lane 2: orders, picking, packing
    card("order", "step2", 0, 3, "Order arrives", "customer / production orders")
    card("release", "decision", 1, 3, "Release: batch and schedule", "when and in which batches", chips=list(release_labels))
    card("tour", "step2", 2, 3, "Pick list", "orders of one tour")
    card("routing", "decision", 3, 3, "Walking order", "route through the stops", chips=choices.get("routing", []))
    pick_lines = _phase_lines(t.pick_steps, "line", "unit")
    extra = [[f"article to unpack: {len(t.unpack_steps)} phases", f"{_sec(sum(x.seconds for x in t.unpack_steps))} + {_sec(sum(x.per_unit for x in t.unpack_steps))}/unit"],
             [f"article to repack: {len(t.repack_steps)} phases", f"{_sec(sum(x.seconds for x in t.repack_steps))} + {_sec(sum(x.per_unit for x in t.repack_steps))}/unit"]]
    if rack and sc.pick_from_rack:
        extra.append(["from a rack pallet: extra", f"{_sec(t.rack_pick_base)} + {_sec(t.rack_pick_level_s)}/level"])
    card("pick", "step2", 4, 3, "Pick at the shelf", _sum(t.pick_steps, "line"), pick_lines + extra)
    if sc.pack_by_steps:
        card("pack", "step2", 5, 3, "Pack", _sum(t.pack_steps, "order", "order line"), _phase_lines(t.pack_steps, "order", "line"))
    else:
        card("pack", "step2", 5, 3, "Pack", f"{_sec(t.pack_base)} + {_sec(t.pack_per_line)} per line", note=f"phases are off ({ref('packing')})")
    arrow("order", "release"); arrow("release", "tour"); arrow("tour", "routing"); arrow("routing", "pick"); arrow("pick", "pack")
    arrow("shelf", "pick", "b", "t", "stock", dashed=True)
    # ---- dispatching: all tasks
    todo = (["unloading"] if ib.trucks else []) + ["depalletizing", "putaway"] + (["replenishment"] if rack else []) + ["pick tours", "packing"]
    card("dispatch", "decision", 0, 4, "Dispatching: who takes which task?", "a free worker picks its next task from all open tasks: " + ", ".join(todo),
         chips=choices.get("dispatching", []), span=True)
    cap = f"{n_variants} combination(s) of the selected options" if n_variants else ""
    return dict(cards=cards, arrows=arrows, lanes=[dict(title=a, color=b, rows=c) for a, b, c in LANES], caption=cap)


_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
*{box-sizing:border-box}html,body{margin:0;height:100%;font-family:'Segoe UI',Helvetica,Arial,sans-serif;color:#202124}
#bar{position:absolute;top:8px;right:10px;z-index:20;display:flex;gap:4px;align-items:center}
#bar button{border:1px solid #dadce0;background:#fff;border-radius:6px;padding:3px 10px;font-size:15px;cursor:pointer}
#bar span{font-size:11px;color:#5f6368;margin-right:6px}
#view{position:absolute;inset:0;overflow:hidden;cursor:grab;border:1px solid #e8eaed;border-radius:8px;background:#fff}
#view.drag{cursor:grabbing}#stage{position:absolute;left:0;top:0;transform-origin:0 0}
.lane{position:absolute;border-radius:14px;opacity:.55}
.lane-t{position:absolute;font-weight:700;font-size:15px;color:#3c4043;letter-spacing:.2px}
.card{position:absolute;border-radius:10px;background:#fff;border:1.5px solid #bdc1c6;box-shadow:0 1px 3px rgba(60,64,67,.18);overflow:hidden;z-index:3}
.card.dim{opacity:.45;border-style:dashed}
.card .hd{padding:7px 11px 5px;font-weight:700;font-size:14px;line-height:1.25}
.card .meta{padding:0 11px 5px;font-size:11.5px;color:#5f6368;line-height:1.3}
.card .tg{margin:2px 11px 7px;padding:3px 8px;font-size:11.5px;font-weight:600;color:#1a73e8;background:#e8f0fe;border-radius:6px;cursor:pointer;user-select:none}
.card .tg:hover{background:#d2e3fc}.card .ph.sh{padding-bottom:3px}
.card .ph{margin:3px 11px 0;padding:0 0 7px;font-size:11.5px;line-height:1.3}
.card .ph div{display:flex;justify-content:space-between;gap:10px;padding:2px 0;border-top:1px solid #f1f3f4}
.card .ph div b{font-weight:600;white-space:nowrap;color:#3c4043}
.card .note{padding:0 11px 8px;font-size:11px;color:#80868b;font-style:italic;line-height:1.3}
.step{border-top:5px solid #34a853}.step2{border-top:5px solid #ea4335}.store{border-top:5px solid #9aa0a6;background:#f8f9fa}
.decision{border:1.5px solid #f9ab00;border-left:6px solid #f9ab00;background:#fffbea}
.decision .tag{display:inline-block;margin:7px 0 0 11px;padding:1px 7px;border-radius:9px;background:#f9ab00;color:#fff;font-size:10px;font-weight:700;letter-spacing:.5px}
.chips{padding:2px 11px 9px;display:flex;flex-wrap:wrap;gap:4px}
.chip{background:#fff;border:1px solid #f9ab00;color:#9a5b00;border-radius:12px;padding:2px 9px;font-size:12px;font-weight:600}
svg{position:absolute;left:0;top:0;z-index:2;overflow:visible}
.al{font-size:11px;fill:#5f6368;font-weight:600}
</style></head><body>
<div id="bar"><span>mouse wheel = zoom · drag = move · click a phase list to fold</span><button id="xa" title="expand all phase lists">&#9662; all</button><button id="ca" title="collapse all phase lists">&#9656; all</button><button id="zi">+</button><button id="zo">&minus;</button><button id="fit">fit</button><button id="one">100 %</button></div>
<div id="view"><div id="stage"></div></div>
<script>
const SPEC = __SPEC__;
const CW = 262, GX = 78, GY = 46, PAD = 34, LANE_HEAD = 44, LANE_FOOT = 26;
const view = document.getElementById('view'), stage = document.getElementById('stage');
const el = (t, c, txt) => { const e = document.createElement(t); if (c) e.className = c; if (txt !== undefined) e.textContent = txt; return e; };
const FOLD = 4, open = {};                       // phase lists longer than FOLD lines start folded
let W = 1, H = 1, k = 1, x = 0, yy = 0;
function render() {
stage.innerHTML = '';
const els = {};
for (const c of SPEC.cards) {
  const d = el('div', 'card ' + c.kind + (c.dim ? ' dim' : '')); d.style.width = CW + 'px';
  if (c.kind === 'decision') d.appendChild(el('div', 'tag', 'STRATEGY'));
  d.appendChild(el('div', 'hd', c.title));
  if (c.meta) d.appendChild(el('div', 'meta', c.meta));
  if (c.lines.length) {
    const fold = c.lines.length > FOLD, shown = !fold || open[c.id];
    if (shown) { const p = el('div', 'ph'); for (const [a, b] of c.lines) { const r = el('div'); r.appendChild(el('span', '', a)); r.appendChild(el('b', '', b || '')); p.appendChild(r); } d.appendChild(p); }
    if (fold) { const t = el('div', 'tg', (shown ? '\u25BE hide the ' : '\u25B8 show the ') + c.lines.length + ' phases'); t.onmousedown = e => e.stopPropagation(); t.onclick = () => { open[c.id] = !open[c.id]; render(); }; d.appendChild(t); }
  }
  if (c.chips) { const ch = el('div', 'chips'); for (const x of (c.chips.length ? c.chips : ['-'])) ch.appendChild(el('span', 'chip', x)); d.appendChild(ch); }
  if (c.note) d.appendChild(el('div', 'note', c.note));
  d.style.visibility = 'hidden'; stage.appendChild(d); els[c.id] = d; c.el = d;
}
const maxCol = Math.max(...SPEC.cards.filter(c => !c.span).map(c => c.col));
W = PAD * 2 + (maxCol + 1) * CW + maxCol * GX;
for (const c of SPEC.cards) if (c.span) c.el.style.width = (W - 2 * PAD) + 'px';
// ---- rows (height = tallest card), lanes
const rows = {}; for (const c of SPEC.cards) rows[c.row] = Math.max(rows[c.row] || 0, c.el.offsetHeight);
const rowIds = Object.keys(rows).map(Number).sort((a, b) => a - b);
const rowY = {}, laneBox = []; let y = PAD;
const laneOf = r => SPEC.lanes.findIndex(l => l.rows.includes(r));
let lastLane = -2;
for (const r of rowIds) {
  const ln = laneOf(r);
  if (ln !== lastLane) { if (lastLane >= 0) { laneBox[lastLane].y1 = y - GY + LANE_FOOT; y += LANE_FOOT - GY + 22; } if (ln >= 0) { laneBox[ln] = { y0: y, y1: 0 }; y += LANE_HEAD; } lastLane = ln; }
  rowY[r] = y; y += rows[r] + GY;
}
if (lastLane >= 0) laneBox[lastLane].y1 = y - GY + LANE_FOOT;
H = y - GY + PAD;
SPEC.lanes.forEach((l, i) => { const b = laneBox[i]; if (!b) return; const d = el('div', 'lane'); d.style.cssText = `left:${PAD / 2}px;top:${b.y0}px;width:${W - PAD}px;height:${b.y1 - b.y0}px;background:${l.color}`; stage.insertBefore(d, stage.firstChild);
  const t = el('div', 'lane-t', l.title); t.style.cssText = `left:${PAD}px;top:${b.y0 + 10}px`; stage.appendChild(t); });
for (const c of SPEC.cards) { c.x = PAD + c.col * (CW + GX); c.y = rowY[c.row]; c.w = c.span ? W - 2 * PAD : CW; c.h = c.el.offsetHeight;
  c.el.style.left = c.x + 'px'; c.el.style.top = c.y + 'px'; c.el.style.visibility = 'visible'; }
// ---- arrows
const NS = 'http://www.w3.org/2000/svg', svg = document.createElementNS(NS, 'svg'); svg.setAttribute('width', W); svg.setAttribute('height', H);
svg.innerHTML = '<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#5f6368"/></marker></defs>';
stage.appendChild(svg);
const byId = Object.fromEntries(SPEC.cards.map(c => [c.id, c]));
const pt = (c, s) => s === 'r' ? [c.x + c.w, c.y + c.h / 2] : s === 'l' ? [c.x, c.y + c.h / 2] : s === 't' ? [c.x + c.w / 2, c.y] : [c.x + c.w / 2, c.y + c.h];
for (const a of SPEC.arrows) {
  const A = byId[a.a], B = byId[a.b]; if (!A || !B) continue;
  const [x1, y1] = pt(A, a.sa), [x2, y2] = pt(B, a.sb); let d, lx, ly;
  if (a.sa === 'r' || a.sa === 'l') { const mx = (x1 + x2) / 2; d = Math.abs(y1 - y2) < 1 ? `M${x1},${y1} L${x2},${y2}` : `M${x1},${y1} L${mx},${y1} L${mx},${y2} L${x2},${y2}`; lx = (x1 + x2) / 2; ly = y1 - 6; }
  else { const my = (y1 + y2) / 2; d = Math.abs(x1 - x2) < 1 ? `M${x1},${y1} L${x2},${y2}` : `M${x1},${y1} L${x1},${my} L${x2},${my} L${x2},${y2}`; lx = x1 + 8; ly = my - 6; }
  const p = document.createElementNS(NS, 'path'); p.setAttribute('d', d); p.setAttribute('fill', 'none'); p.setAttribute('stroke', '#5f6368'); p.setAttribute('stroke-width', '1.8');
  p.setAttribute('stroke-linejoin', 'round'); p.setAttribute('marker-end', 'url(#ah)'); if (a.dashed) p.setAttribute('stroke-dasharray', '6 4'); svg.appendChild(p);
  if (a.label) { const t = document.createElementNS(NS, 'text'); t.setAttribute('x', lx); t.setAttribute('y', ly); t.setAttribute('class', 'al'); t.setAttribute('text-anchor', (a.sa === 'r' || a.sa === 'l') ? 'middle' : 'start'); t.textContent = a.label; svg.appendChild(t); }
}
if (SPEC.caption) { const t = el('div', 'lane-t', SPEC.caption); t.style.cssText = `left:${PAD}px;top:6px;font-size:12px;font-weight:600;color:#80868b`; stage.appendChild(t); }
stage.style.width = W + 'px'; stage.style.height = H + 'px';
}
// ---- zoom / pan
const apply = () => { stage.style.transform = `translate(${x}px,${yy}px) scale(${k})`; };
function fit() { const r = view.getBoundingClientRect(); k = Math.min(r.width / W, r.height / H); x = (r.width - W * k) / 2; yy = (r.height - H * k) / 2; apply(); }
function zoomAt(f, cx, cy) { const nk = Math.max(0.1, Math.min(6, k * f)); x = cx - (cx - x) * nk / k; yy = cy - (cy - yy) * nk / k; k = nk; apply(); }
view.addEventListener('wheel', e => { e.preventDefault(); const r = view.getBoundingClientRect(); zoomAt(e.deltaY < 0 ? 1.15 : 1 / 1.15, e.clientX - r.left, e.clientY - r.top); }, { passive: false });
let drag = null;
view.addEventListener('mousedown', e => { drag = [e.clientX - x, e.clientY - yy]; view.classList.add('drag'); });
window.addEventListener('mouseup', () => { drag = null; view.classList.remove('drag'); });
window.addEventListener('mousemove', e => { if (drag) { x = e.clientX - drag[0]; yy = e.clientY - drag[1]; apply(); } });
const ctr = () => { const r = view.getBoundingClientRect(); return [r.width / 2, r.height / 2]; };
document.getElementById('zi').onclick = () => zoomAt(1.4, ...ctr());
document.getElementById('zo').onclick = () => zoomAt(1 / 1.4, ...ctr());
document.getElementById('fit').onclick = fit;
document.getElementById('one').onclick = () => { const [cx, cy] = ctr(); zoomAt(1 / k, cx, cy); };
document.getElementById('xa').onclick = () => { SPEC.cards.forEach(c => open[c.id] = true); render(); };
document.getElementById('ca').onclick = () => { SPEC.cards.forEach(c => open[c.id] = false); render(); };
window.addEventListener('resize', fit); render(); fit();
</script></body></html>"""


def flow_html(spec: dict) -> str:
    """Self-contained zoomable / pannable page for st.iframe."""
    return _HTML.replace("__SPEC__", json.dumps(spec).replace("</", "<\\/"))
