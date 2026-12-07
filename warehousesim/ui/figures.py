from __future__ import annotations

import numpy as np
import plotly.graph_objects as go

from ..model.layout import Layout
from .replay import Replay

STATE_COLOR = {"idle": "#9aa0a6", "pick": "#1a73e8", "putaway": "#e8710a", "pack": "#188038",
               "return_check": "#a142f4",
               "pick_forklift": "#d93025", "pick_team": "#9334e6", "depalletize": "#12b5cb",
               "putaway_shelf": "#f29900", "deliver": "#a52714", "assist": "#9334e6", "replenish": "#f2a600"}
ZONE_COLOR = {"inbound": "#e8710a", "packing": "#188038", "outbound": "#d93025", "returns": "#a142f4",
              "oversize": "#795548", "gitterbox": "#a52714", "production": "#a52714"}


def _base_traces(lay: Layout):
    xs, ys = [], []
    for a, b in lay.graph.edges:
        ia, ib = lay.index[a], lay.index[b]
        xs += [lay.xy[ia, 0], lay.xy[ib, 0], None]
        ys += [lay.xy[ia, 1], lay.xy[ib, 1], None]
    edges = go.Scatter(x=xs, y=ys, mode="lines", line=dict(color="#dadce0", width=1),
                       hoverinfo="skip", showlegend=False)
    zones = [(n, m) for n, m in lay.meta.items() if m["zone"] in ZONE_COLOR]
    hall = go.Scatter(x=[m["x"] for _, m in zones], y=[m["y"] for _, m in zones], mode="markers+text",
                      text=[n for n, _ in zones], textposition="top center",
                      marker=dict(size=22, symbol="square", color=[ZONE_COLOR[m["zone"]] for _, m in zones]),
                      hoverinfo="text", showlegend=False)
    return edges, hall


def warehouse_figure(rp: Replay, times: list[float], height=620) -> go.Figure:
    lay = rp.lay
    storage = np.array([i for i, n in enumerate(lay.names) if lay.meta[n]["zone"] == "storage"])

    def dyn(t):
        fill = rp.fill(t)[storage]
        shelf = go.Scatter(x=lay.xy[storage, 0], y=lay.xy[storage, 1], mode="markers", name="Regal",
                           marker=dict(symbol="square", size=9, color=fill, cmin=0, cmax=1,
                                       colorscale="YlOrRd", showscale=True,
                                       colorbar=dict(title="Füllgrad", len=0.5)),
                           text=[f"{lay.names[i]}: {f:.0%}" for i, f in zip(storage, fill)],
                           hoverinfo="text")
        p = rp.positions(t)
        workers = go.Scatter(x=p.x, y=p.y, mode="markers+text", text=p.worker, textposition="bottom center",
                             marker=dict(size=13, color=[STATE_COLOR.get(s, "#000") for s in p.state],
                                         line=dict(width=1, color="white")),
                             hovertext=p.state, name="Mitarbeiter", showlegend=False)
        return shelf, workers

    edges, hall = _base_traces(lay)
    shelf0, w0 = dyn(times[0])
    fig = go.Figure(data=[edges, hall, shelf0, w0])
    fig.frames = [go.Frame(data=list(dyn(t)), traces=[2, 3], name=str(int(t))) for t in times]
    steps = [dict(method="animate", label=f"{int(t % 86400 // 3600):02d}:{int(t % 3600 // 60):02d}",
                  args=[[str(int(t))], dict(mode="immediate", frame=dict(duration=0, redraw=True),
                                            transition=dict(duration=0))]) for t in times]
    fig.update_layout(
        height=height, margin=dict(l=0, r=0, t=0, b=0), plot_bgcolor="white",
        xaxis=dict(visible=False, scaleanchor="y"), yaxis=dict(visible=False, autorange="reversed"),
        updatemenus=[dict(type="buttons", x=0.0, y=-0.02, buttons=[
            dict(label="▶ Play", method="animate",
                 args=[None, dict(frame=dict(duration=120, redraw=True), fromcurrent=True,
                                  transition=dict(duration=0))]),
            dict(label="⏸ Pause", method="animate",
                 args=[[None], dict(mode="immediate", frame=dict(duration=0), transition=dict(duration=0))])])],
        sliders=[dict(steps=steps, x=0.12, len=0.88, currentvalue=dict(prefix="Uhrzeit: "))])
    return fig
