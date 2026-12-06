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


def build(days, orders, skus, seed, pickers, drivers, packers, forklifts, strat, aisle_cap=2, stations=3) -> Scenario:
    sc = Scenario(seed=seed, forklifts=forklifts, aisle_capacity=aisle_cap, pack_stations=stations)
    sc.workload.days, sc.workload.orders, sc.workload.skus = days, orders, skus
    sc.workers = [
        WorkerGroup(role="picker", count=pickers, skills=["pick", "return_check"], shift=(6, 14)),
        WorkerGroup(role="picker", count=pickers, skills=["pick", "return_check"], shift=(14, 22)),
        WorkerGroup(role="driver", count=drivers, skills=["putaway"], start="IN", shift=(6, 14)),
        WorkerGroup(role="driver", count=drivers, skills=["putaway"], start="IN", shift=(14, 22)),
        WorkerGroup(role="packer", count=packers, skills=["pack"], shift=(6, 14)),
        WorkerGroup(role="packer", count=packers, skills=["pack"], shift=(14, 22)),
    ]
    for k, v in strat.items():
        setattr(sc.strategies, k, v)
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

sc = build(days, orders, skus, seed, pickers, drivers, packers, forklifts, strat, aisle_cap, stations)
layout = _layout(sc.model_dump_json())
ev, horizon = _run(sc.model_dump_json())
K = kpis(ev, horizon)

tab_kpi, tab_anim, tab_cmp, tab_real = st.tabs(["KPIs", "2D-Ansicht", "Strategievergleich", "Realdaten"])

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
                       {**strat, "putaway": p_, "dispatching": d_, "routing": r_}, aisle_cap, stations)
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
