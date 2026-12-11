"""WMS-style CSV import/export. Real data -> the same Workload tables the synthetic generator
produces (+ a RealLog with the observed outcome for validation).

Expected files in a folder (column names remappable via `mapping`, see docs/real-data.md):
  orders.csv     order_id, created_at, promised_ship_at, sku, qty        (one row per line)
  receipts.csv   delivery_id, arrived_at, sku, qty                       (one row per handling unit)
  returns.csv    return_id, received_at, sku, qty
  articles.csv   sku, unit_volume_l [, hazmat]
  stock.csv      sku, qty                                  (optional: opening inventory)
  shipments.csv  order_id, shipped_at                      (optional: observed outcome)
  tasks.csv      task_type, worker, started_at, finished_at (optional: observed task times)
  putaways.csv   key, node                                 (optional: observed putaway decisions)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from .synthetic import DAY, Workload

DEFAULT_COLS = {
    "orders": dict(order_id="order_id", ts="created_at", due_ts="promised_ship_at", sku="sku", qty="qty",
                   kind="order_type"),
    "deliveries": dict(delivery_id="delivery_id", ts="arrived_at", sku="sku", qty="qty"),
    "returns": dict(return_id="return_id", ts="received_at", sku="sku", qty="qty"),
    "skus": dict(sku="sku", unit_volume="unit_volume_l", hazmat="hazmat", length_cm="length_cm",
                 width_cm="width_cm", height_cm="height_cm", oversize="oversize", weight_kg="weight_kg",
                 racking="racking", handling="handling",
                 putaway_mode="putaway_mode", fixed_location="fixed_location"),
    "stock": dict(sku="sku", qty="qty"),
    "shipments": dict(order_id="order_id", shipped="shipped_at"),
    "tasks": dict(kind="task_type", worker="worker", start="started_at", end="finished_at"),
    "putaways": dict(key="key", node="node"),
}
FILES = dict(orders="orders.csv", deliveries="receipts.csv", returns="returns.csv", skus="articles.csv",
             stock="stock.csv", shipments="shipments.csv", tasks="tasks.csv", putaways="putaways.csv")
REQUIRED = {"orders", "deliveries", "returns", "skus"}
OPTIONAL_COLS = {"skus": {"hazmat", "length_cm", "width_cm", "height_cm", "oversize", "weight_kg", "racking", "handling", "putaway_mode",
                              "fixed_location"},
                 "orders": {"due_ts", "kind"}}
OVERSIZE_MIN_LENGTH_CM = 150.0     # default rule if articles.csv has dimensions but no oversize flag


@dataclass
class RealLog:
    orders: pd.DataFrame            # order_id, arrived, shipped (seconds since origin; shipped may be NaN)
    tasks: pd.DataFrame | None      # kind, worker, start, end, dur
    origin: pd.Timestamp
    putaways: pd.DataFrame | None = None


@dataclass
class ImportReport:
    messages: list[str] = field(default_factory=list)
    rows: dict[str, int] = field(default_factory=dict)

    def warn(self, msg: str):
        self.messages.append(msg)

    def __str__(self):
        return "\n".join(f"{k}: {v} rows" for k, v in self.rows.items()) + "\n" + "\n".join("! " + m for m in self.messages)


def _read(folder: Path, table: str, mapping: dict | None, rep: ImportReport) -> pd.DataFrame | None:
    path = folder / FILES[table]
    if not path.exists():
        if table in REQUIRED:
            raise FileNotFoundError(f"required file missing: {path}")
        return None
    cols = {**DEFAULT_COLS[table], **((mapping or {}).get(table) or {})}
    df = pd.read_csv(path)
    missing = [v for k, v in cols.items() if v not in df.columns and k not in OPTIONAL_COLS.get(table, ())]
    if missing:
        raise ValueError(f"{path.name}: missing columns {missing} (have {list(df.columns)})")
    df = df.rename(columns={v: k for k, v in cols.items()})
    rep.rows[table] = len(df)
    return df[[k for k in cols if k in df.columns]]


def _to_seconds(s: pd.Series, origin: pd.Timestamp, tz: str | None) -> pd.Series:
    t = pd.to_datetime(s, errors="coerce")
    if getattr(t.dt, "tz", None) is not None:
        t = t.dt.tz_convert(tz).dt.tz_localize(None) if tz else t.dt.tz_localize(None)
    return (t - origin).dt.total_seconds()


def import_wms(folder, mapping: dict | None = None, tz: str | None = None, cutoff_hour: float = 16.0,
               origin: pd.Timestamp | None = None) -> tuple[Workload, RealLog, ImportReport]:
    folder, rep = Path(folder), ImportReport()
    t = {k: _read(folder, k, mapping, rep) for k in FILES}
    first = pd.concat([pd.to_datetime(t["orders"].ts), pd.to_datetime(t["deliveries"].ts)]).min()
    first = first.tz_localize(None) if first.tzinfo else first
    origin = origin or first.normalize()

    sk = t["skus"].copy()
    if "hazmat" not in sk:
        sk["hazmat"] = False
    sk["hazmat"] = sk["hazmat"].fillna(False).astype(bool)
    dims = ["length_cm", "width_cm", "height_cm"]
    if all(c in sk for c in dims):
        if "oversize" not in sk:
            sk["oversize"] = sk[dims].max(axis=1) >= OVERSIZE_MIN_LENGTH_CM
            rep.warn(f"articles: no oversize flag -> longest side >= {OVERSIZE_MIN_LENGTH_CM:.0f} cm counts as oversize")
    else:
        for c in dims:
            sk[c] = np.cbrt(sk.unit_volume * 1000)
        if "oversize" not in sk:
            sk["oversize"] = False
        rep.warn("articles: no dimensions -> assuming cubes of the given volume, no oversize goods")
    sk["oversize"] = sk["oversize"].fillna(False).astype(bool)
    if "weight_kg" not in sk:
        sk["weight_kg"] = 0.0
        rep.warn("articles: no weight_kg -> no heavy goods (no team picks)")
    sk["weight_kg"] = sk["weight_kg"].fillna(0.0).astype(float)
    if "racking" not in sk:
        sk["racking"] = False
        rep.warn("articles: no racking flag -> only goods too big for a Shelf slot are stored in the Racking")
    sk["racking"] = sk["racking"].fillna(False).astype(bool)
    if "fixed_location" not in sk:
        sk["fixed_location"] = ""
    sk["fixed_location"] = sk["fixed_location"].astype(object).where(sk["fixed_location"].notna(), "").astype(str).str.strip()
    if "putaway_mode" not in sk:       # an article with a fixed location is a fixed article; the rest is chaotic
        sk["putaway_mode"] = np.where(sk["fixed_location"] != "", "fixed", "chaotic")
    sk["putaway_mode"] = sk["putaway_mode"].astype(object).where(sk["putaway_mode"].notna(), "chaotic").astype(str).str.lower()
    bad_m = ~sk["putaway_mode"].isin(("fixed", "chaotic"))
    if bad_m.any():
        rep.warn(f"articles: {int(bad_m.sum())} unknown putaway_mode values (fixed|chaotic) -> chaotic")
        sk.loc[bad_m, "putaway_mode"] = "chaotic"
    if "handling" not in sk:
        sk["handling"] = "direct"
    sk["handling"] = sk["handling"].astype(object).where(sk["handling"].notna(), "direct").astype(str).str.lower()
    bad_h = ~sk["handling"].isin(("direct", "unpack", "repack"))
    if bad_h.any():
        rep.warn(f"articles: {int(bad_h.sum())} unknown handling values (direct|unpack|repack) -> direct")
        sk.loc[bad_h, "handling"] = "direct"
    sk.loc[sk.oversize, "hazmat"] = False
    bad = ~(sk.unit_volume > 0)
    if bad.any():
        rep.warn(f"{int(bad.sum())} articles without valid volume -> median used")
        sk.loc[bad, "unit_volume"] = sk.unit_volume[~bad].median()
    known = set(sk.sku)

    def clean(df, name, tcol="ts"):
        df = df.copy()
        df[tcol] = _to_seconds(df[tcol], origin, tz)
        n0 = len(df)
        df = df[df[tcol].notna() & (df.qty > 0) & df.sku.isin(known)]
        if len(df) < n0:
            rep.warn(f"{name}: dropped {n0 - len(df)} rows (bad time / qty<=0 / unknown article)")
        return df

    orders = clean(t["orders"], "orders")
    if "due_ts" in orders and orders.due_ts.notna().any():
        orders["due_ts"] = _to_seconds(t["orders"].loc[orders.index, "due_ts"], origin, tz)
    else:
        day = np.floor(orders.ts / DAY)
        orders["due_ts"] = np.where(orders.ts % DAY <= (cutoff_hour - 3) * 3600, day * DAY + cutoff_hour * 3600,
                                    (day + 1) * DAY + cutoff_hour * 3600)
        rep.warn("orders: no promised ship time -> derived from cut-off rule")
    dup = orders.duplicated(["order_id", "sku"]).sum()
    if dup:
        rep.warn(f"orders: {dup} duplicate (order, sku) lines merged")
        orders = orders.groupby(["order_id", "sku"], as_index=False, sort=False).agg(
            ts=("ts", "min"), due_ts=("due_ts", "min"), qty=("qty", "sum"),
            **({"kind": ("kind", "first")} if "kind" in orders else {}))
    if "kind" in orders:
        orders["kind"] = orders["kind"].astype(str).str.lower().where(lambda k: k.isin(["customer", "production"]), "customer")
    else:
        orders["kind"] = "customer"
    orders = orders.sort_values(["ts", "order_id"], kind="stable")[["order_id", "ts", "due_ts", "sku", "qty", "kind"]]
    deliveries = clean(t["deliveries"], "receipts").sort_values("ts", kind="stable")
    returns = clean(t["returns"], "returns").sort_values("ts", kind="stable")
    for df in (orders, deliveries, returns):
        df["qty"] = df.qty.astype(int)

    demand = orders.groupby("sku").qty.sum().reindex(sk.sku).fillna(0).to_numpy()
    rank = pd.Series(demand).rank(ascending=False, method="first").to_numpy()
    n = len(sk)
    sk["abc"] = np.where(rank <= 0.2 * n, "A", np.where(rank <= 0.5 * n, "B", "C"))
    stock = t["stock"] if t["stock"] is not None else pd.DataFrame({"sku": [], "qty": []})
    if t["stock"] is None:
        rep.warn("no stock.csv: starting with an empty warehouse")
    last = max(orders.ts.max(), deliveries.ts.max(), returns.ts.max() if len(returns) else 0)
    horizon = float(np.ceil((last + 1) / DAY) * DAY)

    arrived = orders.groupby("order_id").ts.min()
    ship = t["shipments"]
    shipped = (pd.Series(_to_seconds(ship.shipped, origin, tz).to_numpy(), index=ship.order_id).groupby(level=0).min()
               if ship is not None else pd.Series(dtype=float))
    ol = pd.DataFrame({"arrived": arrived, "shipped": shipped.reindex(arrived.index)}).reset_index(names="order_id")
    tasks = None
    if t["tasks"] is not None:
        tk = t["tasks"].copy()
        tk["start"], tk["end"] = _to_seconds(tk.start, origin, tz), _to_seconds(tk.end, origin, tz)
        tk = tk.dropna(subset=["start", "end"])
        tk["dur"] = tk.end - tk.start
        tasks = tk[tk.dur >= 0]
    wl = Workload(sk[["sku", "unit_volume", "abc", "hazmat", *dims, "oversize", "weight_kg", "racking", "handling", "putaway_mode",
                  "fixed_location"]].reset_index(drop=True),
                  stock[stock.sku.isin(known) & (stock.qty > 0)].reset_index(drop=True),
                  deliveries.reset_index(drop=True), orders.reset_index(drop=True),
                  returns.reset_index(drop=True), horizon)
    return wl, RealLog(ol, tasks, origin, t["putaways"]), rep


def scenario_for(wl: Workload, base):
    """Copy of a scenario with horizon/cut-off taken from the data."""
    sc = base.model_copy(deep=True)
    sc.workload.days = int(wl.horizon // DAY)
    due_tod = (wl.orders.due_ts % DAY).median()
    sc.workload.cutoff_hour = float(due_tod / 3600)
    return sc


def export_wms(ev: pd.DataFrame, wl: Workload, folder, origin="2026-03-02") -> None:
    """Write a simulation run in WMS CSV format (to test the pipeline without real data)."""
    f, o = Path(folder), pd.Timestamp(origin)
    f.mkdir(parents=True, exist_ok=True)
    ts = lambda s: (o + pd.to_timedelta(s, unit="s")).dt.strftime("%Y-%m-%d %H:%M:%S")  # noqa: E731
    od = wl.orders.copy()
    od["created_at"], od["promised_ship_at"] = ts(od.ts), ts(od.due_ts)
    od["order_type"] = od["kind"] if "kind" in od else "customer"
    od[["order_id", "created_at", "promised_ship_at", "sku", "qty", "order_type"]].to_csv(f / "orders.csv", index=False)
    d = wl.deliveries.copy()
    d["arrived_at"] = ts(d.ts)
    d[["delivery_id", "arrived_at", "sku", "qty"]].to_csv(f / "receipts.csv", index=False)
    r = wl.returns.copy()
    r["received_at"] = ts(r.ts)
    r[["return_id", "received_at", "sku", "qty"]].to_csv(f / "returns.csv", index=False)
    wl.skus.rename(columns={"unit_volume": "unit_volume_l"})[
        ["sku", "unit_volume_l", "hazmat", "length_cm", "width_cm", "height_cm", "oversize", "weight_kg", "racking", "handling",
         "putaway_mode", "fixed_location"]].to_csv(
        f / "articles.csv", index=False)
    wl.initial_stock.to_csv(f / "stock.csv", index=False)
    sh = ev[ev.event == "shipped"]
    pd.DataFrame({"order_id": sh.order_id, "shipped_at": ts(sh.ts)}).to_csv(f / "shipments.csv", index=False)
    a = ev[(ev.event == "task_start") & (ev["info"] != "assist")][["entity_id", "ts", "worker", "info"]]   # team helpers are no tasks of their own
    b = ev[(ev.event == "task_end") & (ev["info"] != "assist")][["entity_id", "ts"]].rename(columns={"ts": "te"})
    m = a.merge(b, on="entity_id")
    pd.DataFrame({"task_type": m["info"], "worker": m.worker, "started_at": ts(m.ts),
                  "finished_at": ts(m.te)}).to_csv(f / "tasks.csv", index=False)
    st = ev[(ev.event == "stored") & ev["info"].notna()]
    pd.DataFrame({"key": st["info"], "node": st.node}).to_csv(f / "putaways.csv", index=False)
