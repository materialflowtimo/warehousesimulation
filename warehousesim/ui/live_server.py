"""Live view: simulations run one after another in a background thread, paced by a LiveEnvironment, while the browser
player polls a small local HTTP server for the new movement data (Streamlit itself cannot push data to the page).
When a run is finished its results are saved to runs/ (see warehousesim/runs.py) and the next one starts.

    q = start_queue([(name, scenario), ...], speed=600)    # one queue at a time; starting a new one stops the old one
    q.page(layout)                                         # HTML of the player connected to this queue
    q.status()                                             # per run: name, status, run id of the saved result
    stop()

The server listens on 127.0.0.1 only; every queue has a random id in its URL.
"""
from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pandas as pd

from .. import runs as run_store
from ..core.eventlog import COLUMNS
from ..data.synthetic import generate
from ..model.layout import Layout
from ..scenarios import Scenario
from ..sim.engine import Warehouse
from ..sim.live import LiveEnvironment, Stopped
from .player import PlayerBuilder, page

_MAX_ROWS = 20000                 # events per poll (the rest follows with the next poll)
_lock = threading.Lock()
_server: ThreadingHTTPServer | None = None
_queues: dict[str, "LiveQueue"] = {}


class LiveSession:
    """One simulation run in its own thread."""

    def __init__(self, sc: Scenario, wl, layout: Layout, speed: float = 60.0, paused: bool = False, lookahead: float = 1.0):
        self.id = uuid.uuid4().hex
        self.env = LiveEnvironment(speed=speed, lookahead=lookahead, paused=paused)
        self.builder = PlayerBuilder(layout)
        self.horizon = float(wl.horizon + sc.drain_days * 86400)
        self.wh: Warehouse | None = None
        self.error: str | None = None
        self.done = False
        self._poll_lock = threading.Lock()
        self._sc, self._wl, self._layout = sc, wl, layout
        self.thread = threading.Thread(target=self._run, daemon=True, name=f"live-{self.id[:6]}")
        self.thread.start()

    def _run(self) -> None:
        try:
            self.wh = Warehouse(self._sc, self._wl, self._layout, env=self.env)
            self.wh.run()
        except Stopped:
            pass
        except Exception as e:                                  # shown in the player instead of dying silently
            self.error = f"{type(e).__name__}: {e}"
        self.done = True

    def static(self) -> dict:
        return self.builder.static(self.horizon)

    def poll(self, cursor: int) -> dict:
        rows = self.wh.log.rows if self.wh is not None else []
        end = min(len(rows), cursor + _MAX_ROWS)
        with self._poll_lock:                                   # the builder keeps state between polls
            chunk = self.builder.chunk(pd.DataFrame(rows[cursor:end], columns=COLUMNS))
        return {"chunk": chunk, "cursor": end, "vt": self.env.view_time(), "speed": self.env.speed,
                "paused": self.env.paused, "done": self.done and end >= len(rows), "error": self.error}


@dataclass
class Job:
    name: str
    scenario: Scenario
    status: str = "queued"            # queued | running | saving | done | error | stopped
    run_id: str | None = None
    error: str | None = None


class LiveQueue:
    def __init__(self, jobs: list[tuple[str, Scenario]], speed: float = 600.0, paused: bool = False,
                 save: bool = True, runs_dir=None):
        self.id = uuid.uuid4().hex
        self.jobs = [Job(n, s) for n, s in jobs]
        self.speed, self.paused, self.save, self.runs_dir = float(speed), bool(paused), save, runs_dir
        self.current: LiveSession | None = None
        self.current_job: Job | None = None
        self.finished = False
        self._stop = False
        self.thread = threading.Thread(target=self._loop, daemon=True, name=f"queue-{self.id[:6]}")
        self.thread.start()

    # ---- the runner
    def _loop(self) -> None:
        for job in self.jobs:
            if self._stop:
                job.status = "stopped"
                continue
            job.status = "running"
            try:
                sc = job.scenario
                s = LiveSession(sc, generate(sc.workload, sc.seed), Layout(sc.layout), self.speed, self.paused)
                self.current, self.current_job = s, job
                s.thread.join()
                if self._stop:
                    job.status = "stopped"
                elif s.error:
                    job.status, job.error = "error", s.error
                elif self.save and s.wh is not None:
                    job.status = "saving"
                    job.run_id = run_store.save_run(sc, s.wh.log.to_dataframe(), s.wh.t_end, job.name, self.runs_dir)
                    job.status = "done"
                else:
                    job.status = "done"
            except Exception as e:
                job.status, job.error = "error", f"{type(e).__name__}: {e}"
        self.finished = True

    # ---- for the player
    def status(self) -> list[dict]:
        return [{"n": i + 1, "name": j.name, "status": j.status, "run_id": j.run_id, "error": j.error}
                for i, j in enumerate(self.jobs)]

    def poll(self, sid: str, cursor: int) -> dict:
        s, job = self.current, self.current_job
        if s is None:
            return {"wait": True, "queue_done": self.finished, "total": len(self.jobs)}
        reset = s.id != sid
        out = s.poll(0 if reset else cursor)
        out.update({"sid": s.id, "reset": reset, "queue_done": self.finished, "total": len(self.jobs),
                    "job": {"n": self.jobs.index(job) + 1, "name": job.name, "status": job.status}})
        if reset:
            out["static"] = s.static()
        return out

    def control(self, q: dict) -> dict:
        s = self.current
        if "speed" in q:
            self.speed = float(q["speed"][0])
            if s:
                s.env.set_speed(self.speed)
        if "pause" in q:
            self.paused = True
            if s:
                s.env.pause()
        if "resume" in q:
            self.paused = False
            if s:
                s.env.resume()
        if "stop" in q:
            self.stop()
        return {"ok": True}

    def page(self, layout: Layout, horizon: float, height: int = 700) -> str:
        base = f"http://127.0.0.1:{_ensure_server()}/live/{self.id}"
        return page({"static": PlayerBuilder(layout).static(horizon), "chunk": None}, height, live={"base": base})

    def stop(self) -> None:
        self._stop = True
        if self.current:
            self.current.env.stop()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):                                  # keep the console quiet
        pass

    def do_GET(self):
        u = urlparse(self.path)
        parts = u.path.strip("/").split("/")
        q = parse_qs(u.query)
        qu = _queues.get(parts[1]) if len(parts) == 3 and parts[0] == "live" else None
        if qu is None:
            self._send(404, {"error": "unknown queue"})
        elif parts[2] == "poll":
            self._send(200, qu.poll(q.get("sid", [""])[0], int(q.get("cursor", ["0"])[0])))
        elif parts[2] == "ctl":
            self._send(200, qu.control(q))
        else:
            self._send(404, {"error": "unknown request"})

    def _send(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")    # the player page runs in an iframe of another origin
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _ensure_server() -> int:
    global _server
    with _lock:
        if _server is None:
            _server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
            threading.Thread(target=_server.serve_forever, daemon=True, name="live-http").start()
        return _server.server_address[1]


def start_queue(jobs: list[tuple[str, Scenario]], speed: float = 600.0, paused: bool = False, save: bool = True,
                runs_dir=None) -> LiveQueue:
    stop()
    q = LiveQueue(jobs, speed, paused, save, runs_dir)
    with _lock:
        _queues[q.id] = q
    return q


def stop() -> None:
    with _lock:
        old = list(_queues.values())
        _queues.clear()
    for q in old:
        q.stop()
