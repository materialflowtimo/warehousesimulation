"""Streamlit dashboard:  streamlit run warehousesim/ui/dashboard.py"""
from __future__ import annotations

import itertools

import pandas as pd
import plotly.express as px
import streamlit as st

from warehousesim.analysis.kpis import kpis, order_table, queue_series, worker_table
from warehousesim.api import run
from warehousesim.data.synthetic import DAY, generate
from warehousesim.model.layout import Layout
from warehousesim.scenarios import Scenario, WorkerGroup
from warehousesim.strategies import REGISTRY
from warehousesim.ui.figures import warehouse_figure
from warehousesim.ui.replay import Replay

st.set_page_config(page_title="Warehouse Simulation", layout="wide")
st.title("Warehouse Simulation")


@st.cache_resource
def _layout(cfg_json: str) -> Layout:
    return Layout(Scenario.model_validate_json(cfg_json).layout)


@st.cache_data(show_spinner="Synthetische Daten werden erzeugt …")
def _workload(cfg_json: str):
    sc = Scenario.model_validate_json(cfg_json)
    return generate(sc.workload, sc.seed)


@st.cache_data(show_spinner="Simulation läuft …")
def _run(cfg_json: str):
    sc = Scenario.model_validate_json(cfg_json)
    wl = _workload(Scenario(workload=sc.workload, seed=sc.seed).model_dump_json())
    ev, wh = run(sc, wl, _layout(cfg_json))
    return ev, wh.t_end


def build(days, orders, skus, seed, pickers, drivers, packers, forklifts, strat, aisle_cap=2, stations=3,
          aisles=10, positions=25, disr=None) -> Scenario:
    sc = Scenario(seed=seed, forklifts=forklifts, aisle_capacity=aisle_cap, pack_stations=stations)
    sc.workload.days, sc.workload.orders, sc.workload.skus = days, orders, skus
    sc.layout.aisles, sc.layout.positions = aisles, positions
    sc = sc.with_staffing(pickers, drivers, packers)
    for k, v in strat.items():
        setattr(sc.strategies, k, v)
    for k, v in (disr or {}).items():
        setattr(sc.disruptions, k, v)
    return sc


with st.sidebar:
    st.header("Szenario")
    days = st.slider("Tage", 3, 30, 7)
    orders = st.slider("Aufträge gesamt", 500, 10_000, 2000, step=500)
    skus = st.slider("Artikel (SKUs)", 200, 4000, 2000, step=200)
    seed = st.number_input("Seed", 1, 9999, 1)
    st.subheader("Personal je Schicht (Früh/Spät)")
    pickers = st.slider("Kommissionierer", 1, 10, 3)
    drivers = st.slider("Staplerfahrer", 1, 5, 1)
    packers = st.slider("Packer", 1, 8, 2)
    forklifts = st.slider("Stapler (Geräte)", 1, 6, 3)
    aisle_cap = st.slider("Personen je Gang (0 = unbegrenzt)", 0, 4, 2)
    stations = st.slider("Packplätze", 1, 8, 3)
    with st.expander("Layout"):
        aisles = st.slider("Gänge", 4, 16, 10)
        positions = st.slider("Positionen je Gang", 10, 40, 25)
    with st.expander("Störungen"):
        d_abs = st.slider("Abwesenheit je Mitarbeiter/Tag", 0.0, 0.5, 0.0, 0.05)
        d_fk = st.slider("Stapler-Ausfall alle … h (0 = aus)", 0, 48, 0, 4)
        d_day = st.number_input("Nachfragespitze an Tag (-1 = aus)", -1, 30, -1)
        d_fac = st.slider("Spitzenfaktor", 1.0, 3.0, 1.0, 0.25)
    disr = dict(absence_prob=d_abs, forklift_mtbf_h=float(d_fk), surge_day=int(d_day), surge_factor=d_fac)
    st.subheader("Strategien")
    strat = dict(
        putaway=st.selectbox("Einlagerung", list(REGISTRY["putaway"]), index=1),
        dispatching=st.selectbox("Dispatching", list(REGISTRY["dispatching"]), index=1),
        release=st.selectbox("Auftragsfreigabe", list(REGISTRY["release"])),
        routing=st.selectbox("Pick-Routing", list(REGISTRY["routing"]), index=1),
        replenishment=st.selectbox("Nachschub", list(REGISTRY["replenishment"]), index=1),
    )
    if strat["release"] == "wave":
        strat["release"] = {"name": "wave", "interval_min": st.slider("Wellenintervall (min)", 10, 240, 60)}

sc = build(days, orders, skus, seed, pickers, drivers, packers, forklifts, strat, aisle_cap, stations, aisles, positions, disr)
layout = _layout(sc.model_dump_json())
ev, horizon = _run(sc.model_dump_json())
K = kpis(ev, horizon)

tab_kpi, tab_anim, tab_insp, tab_cmp, tab_lay, tab_real = st.tabs(
    ["KPIs", "2D-Ansicht", "Inspektion", "Strategievergleich", "Layout", "Realdaten"])

with tab_kpi:
    c = st.columns(5)
    c[0].metric("Aufträge versandt", f"{K['orders_shipped']:,}", f"von {K['orders_arrived']:,}")
    c[1].metric("Termintreue", f"{K['on_time_rate']:.1%}")
    c[2].metric("Ø Durchlaufzeit", f"{K['lead_time_h_mean']:.1f} h", f"P95 {K['lead_time_h_p95']:.1f} h")
    c[3].metric("Gelaufene Strecke", f"{K['walked_km_total']:.0f} km")
    c[4].metric("Fehlmengen-Positionen", K["lines_short"])
    wt = worker_table(ev, horizon)
    l, r = st.columns(2)
    ot = order_table(ev).dropna(subset=["shipped"])
    l.plotly_chart(px.histogram(ot, x="lead_h", nbins=48, title="Durchlaufzeit je Auftrag (h)"),
                   width="stretch")
    r.plotly_chart(px.bar(wt.reset_index(), x="worker", y="utilization", color="role",
                          title="Auslastung (bezogen auf Schichtzeit)"), width="stretch")
    q = queue_series(ev)
    st.plotly_chart(px.line(q.reset_index(), x="bin", y=list(q.columns),
                            title="Offene Aufgaben (Warteschlangen)").update_xaxes(title="Sekunden"),
                    width="stretch")
    c2 = st.columns(4)
    c2[0].metric("Wartezeit in Gängen", f"{K['aisle_wait_h_total']:.1f} h")
    c2[1].metric("Wartezeit Packplatz", f"{K['pack_wait_h_total']:.1f} h")
    c2[2].metric("Nachschub-Aufgaben", K["replenishments"])
    c2[3].metric("Einlager-Wartezeit Ø", f"{K['putaway_wait_min_mean']/60:.1f} h")
    st.dataframe(wt.round(3))

with tab_anim:
    st.caption("Farbe der Regale = Füllgrad. Punkte = Mitarbeiter (blau: Kommissionieren, orange: Einlagern, "
               "grün: Packen, lila: Retoure, grau: frei).")
    c = st.columns(4)
    day = c[0].number_input("Tag", 0, days + 1, min(1, days))
    start_h = c[1].slider("Start (Uhr)", 0.0, 23.5, 8.0, 0.5)
    win = c[2].slider("Fenster (min)", 10, 240, 60, 10)
    step = c[3].slider("Bildabstand (s)", 10, 120, 30, 10)
    t0 = day * DAY + start_h * 3600
    times = list(range(int(t0), int(t0 + win * 60), step))
    rp = Replay(ev, layout)
    st.plotly_chart(warehouse_figure(rp, [float(t) for t in times]), width="stretch")

with tab_cmp:
    st.caption("Gleiche Daten und Zufallszahlen für alle Varianten (faire Gegenüberstellung).")
    pa = st.multiselect("Einlagerung", list(REGISTRY["putaway"]), ["random", "nearest", "abc"])
    di = st.multiselect("Dispatching", list(REGISTRY["dispatching"]), ["fifo", "nearest", "edd"])
    ro = st.multiselect("Pick-Routing", list(REGISTRY["routing"]), ["nearest_neighbor"])
    if st.button("Vergleich starten") and pa and di and ro:
        rows, prog = [], st.progress(0.0)
        combos = list(itertools.product(pa, di, ro))
        for i, (p_, d_, r_) in enumerate(combos):
            s2 = build(days, orders, skus, seed, pickers, drivers, packers, forklifts,
                       {**strat, "putaway": p_, "dispatching": d_, "routing": r_}, aisle_cap, stations, aisles, positions, disr)
            e2, h2 = _run(s2.model_dump_json())
            rows.append({"putaway": p_, "dispatching": d_, "routing": r_, **kpis(e2, h2)})
            prog.progress((i + 1) / len(combos))
        st.session_state["cmp"] = pd.DataFrame(rows)
    if "cmp" in st.session_state:
        df = st.session_state["cmp"]
        show = ["putaway", "dispatching", "routing", "on_time_rate", "lead_time_h_mean", "lead_time_h_p95",
                "walked_km_total", "putaway_wait_min_mean", "util_picker", "util_driver", "util_packer"]
        st.dataframe(df[[c for c in show if c in df]].round(3), width="stretch")
        df["variant"] = df.putaway + " / " + df.dispatching + " / " + df.routing
        st.plotly_chart(px.bar(df, x="variant", y="walked_km_total", title="Gelaufene Strecke (km)"),
                        width="stretch")

with tab_cmp:
    st.divider()
    st.subheader("Mindest-Personal finden")
    tgt = st.slider("Ziel-Termintreue", 0.80, 1.0, 0.98, 0.01)
    if st.button("Personal-Suche starten"):
        from warehousesim.experiments.optimize import min_staffing
        prog2 = st.progress(0.0)
        tab, best = min_staffing(sc, pickers=(1, 2, 3, 4), drivers=(1, 2), packers=(1, 2), seeds=(seed,), target_on_time=tgt,
                                 progress=lambda f: prog2.progress(f))
        if best is None:
            st.warning("Kein Szenario im Suchraum erreicht das Ziel.")
        else:
            st.success(f"Kleinste passende Besetzung je Schicht (Kommissionierer/Fahrer/Packer): {best.staffing}")
        st.dataframe(tab[["staffing", "heads", "feasible", "on_time_rate", "lead_time_h_mean", "lead_time_h_p95", "util_picker"]].round(3), width="stretch")

with tab_real:
    st.caption("WMS-CSV-Ordner importieren, im Modell nachspielen und gegen die beobachteten Ergebnisse validieren "
               "(Format: docs/real-data.md). Beispiel: examples/fake_real (erfundene 'Realität').")
    folder = st.text_input("Ordner", "examples/fake_real")
    cal = st.checkbox("Handlingzeiten kalibrieren", True)
    rel = st.selectbox("Auftragsfreigabe im Modell", list(REGISTRY["release"]), index=list(REGISTRY["release"]).index("batch"),
                       key="real_rel")
    if st.button("Importieren & validieren"):
        from warehousesim.analysis.validation import validate
        from warehousesim.data.calibration import calibrate_times
        from warehousesim.data.wms import import_wms, scenario_for
        wl, real, rep = import_wms(folder)
        st.text(str(rep))
        scr = scenario_for(wl, Scenario().with_staffing(pickers, drivers, packers))
        scr.strategies.release = rel
        ev0, _ = run(scr, wl)
        v0 = validate(real, ev0)
        st.subheader("Modell mit Standardzeiten")
        st.dataframe(v0.summary.round(3), width="stretch")
        if cal and real.tasks is not None:
            scr.times, _ = calibrate_times(scr, wl, real.tasks)
            ev1, _ = run(scr, wl)
            v1 = validate(real, ev1)
            st.subheader("Nach Kalibrierung")
            st.dataframe(v1.summary.round(3), width="stretch")
            v0 = v1
        d = v0.daily.melt("day", ["real_shipped", "sim_shipped"], var_name="Quelle", value_name="Aufträge")
        st.plotly_chart(px.line(d, x="day", y="Aufträge", color="Quelle", title="Versandte Aufträge je Tag"), width="stretch")

with tab_insp:
    from warehousesim.ui import inspect as ins
    st.subheader("Auftrag")
    shipped = ev[ev.event == "shipped"].order_id.dropna().unique()
    if len(shipped):
        oid = st.selectbox("Auftrag", list(shipped[:2000]), index=min(10, len(shipped) - 1))
        l, r = st.columns([3, 2])
        l.dataframe(ins.order_events(ev, oid), width="stretch", hide_index=True)
        steps = ins.order_steps(ev, oid)
        r.plotly_chart(px.bar(steps, x="Stunden", y="Stufe", orientation="h", title="Wo die Zeit bleibt"), width="stretch")
    st.subheader("Mitarbeiter-Tag")
    wid = sorted(ev[ev.event == "worker_defined"].worker)
    c = st.columns(2)
    w_sel = c[0].selectbox("Mitarbeiter", wid)
    d_sel = c[1].number_input("Tag ", 0, days, min(1, days))
    fig = ins.worker_gantt(ev, w_sel, int(d_sel))
    if fig:
        st.plotly_chart(fig, width="stretch")
    else:
        st.info("An diesem Tag keine Aufgaben.")
    st.subheader("Engpässe")
    l, r = st.columns(2)
    l.plotly_chart(px.bar(ins.aisle_wait_by_aisle(ev, layout), title="Wartezeit am Gang-Eingang (h)"), width="stretch")
    r.plotly_chart(ins.pick_heatmap(ev, layout), width="stretch")

with tab_lay:
    import plotly.graph_objects as go
    from warehousesim.model.layout import Layout as _L
    nd = layout.nodes_df()
    sx, sy = [], []
    for a, b in layout.graph.edges:
        ia, ib = layout.index[a], layout.index[b]
        sx += [layout.xy[ia, 0], layout.xy[ib, 0], None]
        sy += [layout.xy[ia, 1], layout.xy[ib, 1], None]
    fig = go.Figure([go.Scatter(x=sx, y=sy, mode="lines", line=dict(color="#bbb", width=1), hoverinfo="skip"),
                     go.Scatter(x=nd.x, y=nd.y, mode="markers+text", text=[n if z not in ("storage", "crossaisle") else "" for n, z in zip(nd.name, nd.zone)],
                                textposition="top center", marker=dict(size=6, color=["#257de0" if z == "storage" else "#e8710a" for z in nd.zone]),
                                hovertext=nd.name)])
    fig.update_layout(height=560, showlegend=False, yaxis=dict(autorange="reversed", scaleanchor="x"), margin=dict(l=0, r=0, t=10, b=0))
    c = st.columns(4)
    c[0].metric("Lagerplätze", f"{layout.n_slots:,}")
    c[1].metric("Volumen", f"{layout.slot_vol.sum()/1000:,.0f} m³")
    c[2].metric("Weg Eingang → Packen", f"{layout.dist(layout.IN, layout.PACK):.0f} m")
    c[3].metric("Ø Weg Packen → Platz", f"{layout.D[layout.PACK, layout.slot_node].mean():.0f} m")
    st.plotly_chart(fig, width="stretch")
    st.caption("Gänge/Positionen in der Seitenleiste ändern; die Simulation läuft dann auf diesem Layout.")
