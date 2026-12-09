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
               "pick_forklift": "#d93025", "pick_team": "#9334e6", "depalletize": "#12b5cb",
               "putaway_shelf": "#f29900", "deliver": "#a52714", "assist": "#9334e6", "replenish": "#f2a600"}
ZONE_COLOR = {"inbound": "#e8710a", "packing": "#188038", "outbound": "#d93025", "returns": "#a142f4",
              "oversize": "#795548", "gitterbox": "#a52714", "production": "#a52714"}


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


def warehouse_figure(rp: Replay, times: list[float], height=620,
                    detailed_shelf_view=False, shelf_sublocation_count=2,
                    shelf_sublocation_dims_cm=None) -> go.Figure:
    lay = rp.lay
    xy = getattr(lay, "visual_xy", lay.xy)
    storage = np.array([i for i, n in enumerate(lay.names) if lay.meta[n]["zone"] == "storage"])
    storage_fill_index = {int(node): index for index, node in enumerate(storage)}

    def detailed_geometry():
        px_per_m = 1.0 / DEFAULT_PLAN_METRES_PER_PIXEL
        shelf_xy = getattr(lay, "storage_visual_xy", xy)
        polygon_x, polygon_y, center_x, center_y = [], [], [], []
        texts, fill_texts = [], []
        for i in storage:
            node_x, node_y = shelf_xy[i]
            name = lay.names[i]
            if hasattr(lay, "resolved_sublocations"):
                resolved = lay.resolved_sublocations(name)
            else:
                count = max(1, int(shelf_sublocation_count))
                dims = list(shelf_sublocation_dims_cm or [(100.0, 60.0, 66.0)] * count)
                resolved = [{"width_cm": d[0], "length_cm": d[1], "height_cm": d[2]} for d in dims]
            widths = [float(item["width_cm"]) / 100.0 * px_per_m for item in resolved]
            lengths = [float(item["length_cm"]) / 100.0 * px_per_m for item in resolved]
            offset = -sum(widths) / 2.0
            for j in range(len(resolved)):
                width_px, length_px = widths[j], lengths[j]
                left = node_x + offset
                right = left + width_px
                bottom = node_y - length_px / 2.0
                top = node_y + length_px / 2.0
                polygon_x += [left, right, right, left, left, None]
                polygon_y += [bottom, bottom, top, top, bottom, None]
                center_x.append((left + right) / 2.0)
                center_y.append((bottom + top) / 2.0)
                width_cm = resolved[j]["width_cm"]
                length_cm = resolved[j]["length_cm"]
                height_cm = resolved[j]["height_cm"]
                texts.append(f"{name}-{j + 1}: {width_cm:.0f} x {length_cm:.0f} x {height_cm:.0f} cm")
                fill_texts.append(f"{name}-{j + 1}")
                offset += width_px
        return polygon_x, polygon_y, center_x, center_y, texts, fill_texts

    detailed_geometry_cache = detailed_geometry() if detailed_shelf_view else None

    def dyn(t):
        fill = rp.fill(t)[storage]
        shelf_xy = getattr(lay, "storage_visual_xy", xy)
        p = rp.positions(t)
        workers = go.Scatter(x=p.x, y=p.y, mode="markers+text", text=p.worker, textposition="bottom center",
                             marker=dict(size=13, color=[STATE_COLOR.get(s, "#000") for s in p.state],
                                         line=dict(width=1, color="white")),
                             hovertext=p.state, name="Workers", showlegend=False)
        if detailed_shelf_view:
            _, _, center_x, center_y, _, fill_texts = detailed_geometry_cache
            sublocations = rp.shelf_sublocation_states(t, shelf_sublocation_count)
            sublocation_fill = []
            sublocation_text = []
            for state in sublocations:
                node = lay.index[state["node_name"]]
                fill_index = storage_fill_index[node]
                node_fill = 0.0 if np.isnan(fill[fill_index]) else float(fill[fill_index])
                sublocation_fill.append(node_fill)
                if state["empty"]:
                    sublocation_text.append(f"{state['id']}: empty · 0 articles")
                else:
                    article_ids = ", ".join(state["article_ids"])
                    sublocation_text.append(
                        f"{state['id']}: article {state['article_id']} · {state['article_count']} articles"
                        f"{(' · IDs: ' + article_ids) if len(state['article_ids']) > 1 else ''}"
                    )
            shelf = go.Scatter(x=center_x, y=center_y, mode="markers", name="Sublocation fill",
                               marker=dict(symbol="square", size=12, color=sublocation_fill,
                                           cmin=0, cmax=1, colorscale="YlOrRd", showscale=True,
                                           colorbar=dict(title="Fill level", len=0.5)),
                               text=sublocation_text,
                               hoverinfo="text")
            return shelf, workers
        shelf = go.Scatter(x=shelf_xy[storage, 0], y=shelf_xy[storage, 1], mode="markers", name="Shelf fill",
                           marker=dict(symbol="square", size=4, color=fill, cmin=0, cmax=1,
                                       colorscale="YlOrRd", showscale=True,
                                       colorbar=dict(title="Fill level", len=0.5)),
                           text=[f"{lay.names[i]}: {f:.0%}" for i, f in zip(storage, fill)],
                           hoverinfo="text")
        return shelf, workers

    edges, hall = _base_traces(lay)
    shelf0, w0 = dyn(times[0])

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
        polygon_x, polygon_y, _, _, texts, _ = detailed_geometry_cache
        sublocation_outline = go.Scatter(x=polygon_x, y=polygon_y, mode="lines",
                                         line=dict(color="#e8710a", width=1),
                                         hovertext=texts, hoverinfo="text",
                                         name="Shelf sublocations", showlegend=True)
        base = [edges, walking_trace, hall, sublocation_outline, shelf0, w0]
        frame_traces = [4, 5]
    else:
        base = [edges, walking_trace, hall, shelf_nodes, shelf0, w0]
        frame_traces = [4, 5]
    if getattr(lay.cfg, "building_plan", False) and not getattr(lay, "plan_location_map_loaded", False):
        base = []
    fig = go.Figure(data=base)
    fig.frames = [] if not base else [go.Frame(data=list(dyn(t)), traces=frame_traces, name=str(int(t))) for t in times]
    steps = [dict(method="animate", label=f"{int(t % 86400 // 3600):02d}:{int(t % 3600 // 60):02d}",
                  args=[[str(int(t))], dict(mode="immediate", frame=dict(duration=0, redraw=True),
                                            transition=dict(duration=0))]) for t in times]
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
                 args=[None, dict(frame=dict(duration=120, redraw=True), fromcurrent=True,
                                  transition=dict(duration=0))]),
            dict(label="⏸ Pause", method="animate",
                 args=[[None], dict(mode="immediate", frame=dict(duration=0), transition=dict(duration=0))])])],
        sliders=[dict(steps=steps, x=0.12, len=0.88, currentvalue=dict(prefix="Time: "))])
    return fig
