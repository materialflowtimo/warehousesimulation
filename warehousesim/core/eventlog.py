"""Event log: the single source of truth. Simulation writes it; KPIs, UI and
real-data comparison only read it. See docs/event-schema.md."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

SCHEMA_VERSION = 1
COLUMNS = [
    "ts", "event", "entity_type", "entity_id", "worker", "node", "node_to",
    "order_id", "sku", "qty", "slot", "volume", "duration", "info",
]


class EventLog:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def emit(self, ts: float, event: str, entity_type: str = "", entity_id=None, **kw) -> None:
        row = {"ts": float(ts), "event": event, "entity_type": entity_type, "entity_id": entity_id}
        row.update(kw)
        self.rows.append(row)

    def to_dataframe(self) -> pd.DataFrame:
        df = pd.DataFrame(self.rows)
        for c in COLUMNS:
            if c not in df.columns:
                df[c] = None
        return df[COLUMNS].sort_values("ts", kind="stable").reset_index(drop=True)

    def to_parquet(self, path: str | Path) -> None:
        df = self.to_dataframe()
        df["entity_id"] = df["entity_id"].astype("string")
        df["order_id"] = df["order_id"].astype("string")
        df["info"] = df["info"].astype("string")
        df.to_parquet(path)
