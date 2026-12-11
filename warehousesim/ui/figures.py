from __future__ import annotations

import base64
from pathlib import Path

import numpy as np
import plotly.graph_objects as go

from ..model.layout import (DEFAULT_PLAN_METRES_PER_PIXEL, Layout,
                            PLAN_HEIGHT_PX)
from .replay import Replay

STATE_COLOR = {"idle": "#9aa0a6", "pick": "#1a73e8", "putaway": "#e8710a", "pack": "#188038",
               "return_check": "#a142f4",
               "pick_forklift": "#d93025", "pick_team": "#9334e6", "depalletize": "#12b5cb", "unload": "#0b8043",
               "putaway_shelf": "#f29900", "deliver": "#a52714", "assist": "#9334e6", "replenish": "#f2a600"}
ZONE_COLOR = {"inbound": "#e8710a", "packing": "#188038", "outbound": "#d93025", "returns": "#a142f4",
              "oversize": "#795548", "gitterbox": "#a52714", "production": "#a52714", "forklift": "#f29900"}


def _base_traces(lay: Layout):
    xy = getattr(lay, "visual_xy", lay.xy)
    xs, ys = [], []
    for a, b in lay.graph.edges:
        ia, ib = lay.index[a], lay.index[b]
        xs += [xy[ia, 0], xy[ib, 0], None]
        ys += [xy[ia, 1], xy[ib, 1], None]
    edges = go.Scatter(x=xs, y=ys, mode="lines", line=dict(color="#dadce0", width=1),
                       hoverinfo="skip", showlegend=False)
    zones = [(n, m) for n, m in lay.meta.items() if m["zone"] in ZONE_COLOR]
    hall = go.Scatter(x=[xy[lay.index[n], 0] for n, m in zones], y=[xy[lay.index[n], 1] for n, m in zones], mode="markers+text",
                      text=[n for n, _ in zones], textposition="top center",
                      marker=dict(size=22, symbol="square", color=[ZONE_COLOR[m["zone"]] for _, m in zones]),
                      hoverinfo="text", showlegend=True, name="Zones")
    return edges, hall


FILL_BINS = [("empty", "#ececec"), ("1-25 % full", "#fed976"), ("25-50 %", "#fd8d3c"), ("50-75 %", "#e31a1c"),
             ("75-100 %", "#800026")]


def cell_sizes(shelf_xy, storage):
    """Free space per storage node [px] (width, height): up to 90 % of the distance to the next node of the same
    row (x) and of the same column (y). The compartments of a node are fitted into this cell so nothing overlaps."""
    pts = np.array([shelf_xy[i] for i in storage], dtype=float)
    n = len(pts)
    if n < 2:
        return np.full((n, 2), 40.0)
    dx = np.abs(pts[:, None, 0] - pts[None, :, 0])
    dy = np.abs(pts[:, None, 1] - pts[None, :, 1])
    dist = np.hypot(dx, dy)
    np.fill_diagonal(dist, np.inf)
    nn = dist.min(axis=1)
    out = np.empty((n, 2))
    for axis, (along, across) in enumerate(((dx, dy), (dy, dx))):
        mask = (across <= 0.5 * nn[:, None]) & (along > 1e-6)           # neighbours in the same row / column
        d = np.where(mask, along, np.inf).min(axis=1)
        out[:, axis] = 0.9 * np.where(np.isfinite(d), d, nn)
    base = np.median(out, axis=0)                            # one size for all nodes (no row looks bigger)
    w, h = np.full(n, base[0]), np.full(n, base[1])
    ox = dx < (w[:, None] + w[None, :]) / 2 - 1e-6
    oy = dy < (h[:, None] + h[None, :]) / 2 - 1e-6
    ii, jj = np.nonzero(np.triu(ox & oy, 1))                 # real conflicts only (e.g. diagonal neighbours)
    cap_w, cap_h = w.copy(), h.copy()
    for a, b in zip(ii, jj):                                 # caps come from the uniform size: no chain reaction
        if dx[a, b] / base[0] >= dy[a, b] / base[1]:         # shrink the axis that needs the smaller change
            cap_w[[a, b]] = np.minimum(cap_w[[a, b]], 0.98 * max(dx[a, b], 1e-3))
        else:
            cap_h[[a, b]] = np.minimum(cap_h[[a, b]], 0.98 * max(dy[a, b], 1e-3))
    return np.column_stack([cap_w, cap_h])

def shelf_geometry(lay: Layout, shelf_sublocation_count=2, shelf_sublocation_dims_cm=None):
    """Compartment rectangles of every storage node, fitted into the free space between the nodes."""
    storage = np.array([i for i, n in enumerate(lay.names) if lay.meta[n]["zone"] == "storage"])
    xy = getattr(lay, "visual_xy", lay.xy)
    px_per_m = 1.0 / DEFAULT_PLAN_METRES_PER_PIXEL
    shelf_xy = getattr(lay, "storage_visual_xy", xy)
    cells = cell_sizes(shelf_xy, storage)
    polygon_x, polygon_y, center_x, center_y, rects = [], [], [], [], []
    texts, fill_texts = [], []
    for k, i in enumerate(storage):
        node_x, node_y = shelf_xy[i]
        name = lay.names[i]
        if hasattr(lay, "resolved_sublocations"):
            resolved = lay.resolved_sublocations(name)
        else:
            count = max(1, int(shelf_sublocation_count))
            dims = list(shelf_sublocation_dims_cm or [(100.0, 60.0, 66.0)] * count)
            resolved = [{"width_cm": d[0], "length_cm": d[1], "height_cm": d[2]} for d in dims]
        n_c = len(resolved)
        free_w, free_h = float(cells[k, 0]), float(cells[k, 1])
        ncols = max(1, min(n_c, int(np.ceil(np.sqrt(n_c * free_w / max(free_h, 1e-9))))))   # grid like the cell
        nrows = -(-n_c // ncols)
        nat_w = max(float(item["width_cm"]) for item in resolved) / 100.0 * px_per_m          # largest compartment
        nat_l = max(float(item["length_cm"]) for item in resolved) / 100.0 * px_per_m
        cell_w, cell_l = free_w / ncols, free_h / nrows
        scale = min(1.0, cell_w / nat_w, cell_l / nat_l)          # true size if it fits, else shrunk to fit
        for j, item in enumerate(resolved):
            row, col = divmod(j, ncols)
            width_px = float(item["width_cm"]) / 100.0 * px_per_m * scale
            length_px = float(item["length_cm"]) / 100.0 * px_per_m * scale
            cx = node_x + (col - (ncols - 1) / 2.0) * cell_w
            cy = node_y + ((nrows - 1) / 2.0 - row) * cell_l
            left, right = cx - width_px / 2.0, cx + width_px / 2.0
            bottom, top = cy - length_px / 2.0, cy + length_px / 2.0
            polygon_x += [left, right, right, left, left, None]
            polygon_y += [bottom, bottom, top, top, bottom, None]
            rects.append((left, right, bottom, top))
            center_x.append(cx)
            center_y.append(cy)
            width_cm, length_cm, height_cm = item["width_cm"], item["length_cm"], item["height_cm"]
            label = item.get("name", item.get("category", ""))
            texts.append(f"{name}-{j + 1} ({label}): {width_cm:.0f} x {length_cm:.0f} x {height_cm:.0f} cm")
            fill_texts.append(f"{name}-{j + 1}")
    return polygon_x, polygon_y, center_x, center_y, texts, fill_texts, rects


def warehouse_figure(rp: Replay, times: list[float], height=620,
                    detailed_shelf_view=False, shelf_sublocation_count=2,
                    shelf_sublocation_dims_cm=None, frame_ms: int = 120, workers_only: bool = False) -> go.Figure:
    lay = rp.lay
    xy = getattr(lay, "visual_xy", lay.xy)
    storage = np.array([i for i, n in enumerate(lay.names) if lay.meta[n]["zone"] == "storage"])

    def detailed_geometry():
        return shelf_geometry(lay, shelf_sublocation_count, shelf_sublocation_dims_cm)

    detailed_geometry_cache = detailed_geometry() if detailed_shelf_view else None

    def workers_trace(t):
        p = rp.positions(t)
        return go.Scatter(x=p.x, y=p.y, mode="markers+text", text=p.worker, textposition="bottom center",
                          marker=dict(size=13, color=[STATE_COLOR.get(s, "#000") for s in p.state],
                                      line=dict(width=1, color="white")),
                          hovertext=p.activity, hoverinfo="text", name="Workers", showlegend=False)

    def dyn(t):
        fill = rp.fill(t)[storage]
        shelf_xy = getattr(lay, "storage_visual_xy", xy)
        workers = workers_trace(t)
        if detailed_shelf_view:
            _, _, center_x, center_y, _, fill_texts, rects = detailed_geometry_cache
            sublocations = rp.shelf_sublocation_states(t, shelf_sublocation_count)
            sublocation_text, bins = [], []
            for state in sublocations:
                label = state.get("category_name", "")
                if state["empty"]:
                    sublocation_text.append(f"{state['id']} ({label}): empty")
                    bins.append(0)
                else:
                    sublocation_text.append(
                        f"{state['id']} ({label}): SKU {state['article_id']} · {state['article_count']} pcs"
                        f" · {state['fill']:.0%} full")
                    bins.append(1 + min(3, int(state["fill"] * 4)))
            traces = []
            for b, (name_b, color) in enumerate(FILL_BINS):                 # filled rectangles: one trace per fill bin
                xs, ys = [], []
                for (left, right, bottom, top), bb in zip(rects, bins):
                    if bb == b:
                        xs += [left, right, right, left, left, None]
                        ys += [bottom, bottom, top, top, bottom, None]
                traces.append(go.Scatter(x=xs, y=ys, mode="lines", fill="toself", fillcolor=color,
                                         line=dict(width=0), hoverinfo="skip", name=name_b, showlegend=True))
            traces.append(go.Scatter(x=center_x, y=center_y, mode="markers", name="Sublocations", showlegend=False,
                                     marker=dict(size=5, opacity=0, color="#000"), text=sublocation_text,
                                     hoverinfo="text"))
            return (*traces, workers)
        shelf = go.Scatter(x=shelf_xy[storage, 0], y=shelf_xy[storage, 1], mode="markers", name="Shelf fill",
                           marker=dict(symbol="square", size=4, color=fill, cmin=0, cmax=1,
                                       colorscale="YlOrRd", showscale=True,
                                       colorbar=dict(title="Fill level", len=0.5)),
                           text=[f"{lay.names[i]}: {f:.0%}" for i, f in zip(storage, fill)],
                           hoverinfo="text")
        return shelf, workers

    edges, hall = _base_traces(lay)
    first = dyn(times[0])

    walking = np.array([i for i, n in enumerate(lay.names)
                        if lay.meta[n]["zone"] in ("crossaisle", "walking")])
    walking_trace = go.Scatter(x=xy[walking, 0], y=xy[walking, 1], mode="markers",
                               marker=dict(size=7, symbol="circle-open", color="#1a73e8",
                                           line=dict(width=1, color="#1a73e8")),
                               text=[lay.names[i] for i in walking], hoverinfo="text",
                               name="Walking nodes", showlegend=True)
    shelf_nodes = go.Scatter(x=xy[storage, 0], y=xy[storage, 1], mode="markers",
                             marker=dict(size=6, symbol="square-open", color="#e8710a",
                                         line=dict(width=1, color="#e8710a")),
                             text=[lay.names[i] for i in storage], hoverinfo="text",
                             name="Shelf nodes", showlegend=True)

    if detailed_shelf_view:
        polygon_x, polygon_y, _, _, texts, _, _ = detailed_geometry_cache
        sublocation_outline = go.Scatter(x=polygon_x, y=polygon_y, mode="lines",
                                         line=dict(color="#9a9a9a", width=0.5),
                                         hoverinfo="skip", name="Compartment outline", showlegend=False)
        base = [edges, walking_trace, hall, *first[:-1], sublocation_outline, first[-1]]
        frame_traces = list(range(3, 3 + len(first) - 1)) + [3 + len(first)]
    else:
        base = [edges, walking_trace, hall, shelf_nodes, *first]
        frame_traces = [4, 5]
    if getattr(lay.cfg, "building_plan", False) and not getattr(lay, "plan_location_map_loaded", False):
        base = []
    fig = go.Figure(data=base)
    names = [f"{t:.2f}" for t in times]
    if workers_only:                                     # cheap frames: only the workers move (real-time playback)
        fig_frames = [go.Frame(data=[workers_trace(t)], traces=[len(base) - 1], name=n) for t, n in zip(times, names)]
    else:
        fig_frames = [go.Frame(data=list(dyn(t)), traces=frame_traces, name=n) for t, n in zip(times, names)]
    fig.frames = [] if not base else fig_frames
    stride = max(1, -(-len(times) // 200))               # at most ~200 slider positions
    steps = [dict(method="animate", label=f"{int(t % 86400 // 3600):02d}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}",
                  args=[[n], dict(mode="immediate", frame=dict(duration=0, redraw=True),
                                  transition=dict(duration=0))]) for t, n in list(zip(times, names))[::stride]]
    images = []
    if getattr(lay.cfg, "building_plan", False) and not detailed_shelf_view:
        plan = Path(__file__).resolve().parents[2] / "assets" / "warehouse_layout.png"
        if not plan.exists():                            # generic sketch (tools/make_layout_sketch.py) as fallback
            plan = plan.with_name("warehouse_layout_sketch.png")
        if plan.exists():
            data = base64.b64encode(plan.read_bytes()).decode("ascii")
            images = [dict(source=f"data:image/png;base64,{data}", x=0, y=PLAN_HEIGHT_PX,
                           sizex=3370, sizey=2384, xref="x", yref="y", xanchor="left", yanchor="top",
                           sizing="stretch", layer="below")]

    fig.update_layout(
        height=height, margin=dict(l=0, r=0, t=0, b=0), plot_bgcolor="white", images=images,
        xaxis=dict(visible=False, range=[0, 3370], scaleanchor="y") if getattr(lay.cfg, "building_plan", False)
               else dict(visible=False, scaleanchor="y"),
        yaxis=dict(visible=False, range=[0, PLAN_HEIGHT_PX]) if getattr(lay.cfg, "building_plan", False)
               else dict(visible=False, autorange="reversed"),
        updatemenus=[dict(type="buttons", x=0.0, y=-0.02, buttons=[
            dict(label="▶ Play", method="animate",
                 args=[None, dict(frame=dict(duration=frame_ms, redraw=True), fromcurrent=True,
                                  transition=dict(duration=0))]),
            dict(label="⏸ Pause", method="animate",
                 args=[[None], dict(mode="immediate", frame=dict(duration=0), transition=dict(duration=0))])])],
        sliders=[dict(steps=steps, x=0.12, len=0.88, currentvalue=dict(prefix="Time: "))])
    return fig
