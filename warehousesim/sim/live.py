"""Simulation clock tied to the wall clock, for watching a run while it is computed.

`LiveEnvironment` is a normal SimPy Environment whose step() waits until the *view clock* has almost reached the next
event: the view clock runs `speed` simulated seconds per real second and can be paused and re-timed at any moment
(this is what simpy.rt.RealtimeEnvironment does with a fixed factor). The simulation runs `lookahead` real seconds
ahead of the view clock so that the viewer receives every movement before it has to draw it. If the computer cannot
keep up (very high speed) the view clock simply follows the simulation.
"""
from __future__ import annotations

import threading
import time

import simpy


class Stopped(Exception):
    """Raised inside the simulation thread when the live session is stopped."""


class LiveEnvironment(simpy.Environment):
    def __init__(self, speed: float = 60.0, lookahead: float = 1.0, paused: bool = True):
        super().__init__()
        self._lock = threading.Lock()
        self._speed = float(speed)
        self.lookahead = float(lookahead)
        self.paused = bool(paused)
        self.stopped = False
        self._anchor_sim = 0.0
        self._anchor_wall = time.monotonic()

    # ---- the view clock (simulated seconds)
    def _vt(self) -> float:
        return self._anchor_sim if self.paused else self._anchor_sim + (time.monotonic() - self._anchor_wall) * self._speed

    def _reanchor(self, sim: float | None = None) -> None:
        self._anchor_sim = self._vt() if sim is None else sim
        self._anchor_wall = time.monotonic()

    @property
    def speed(self) -> float:
        return self._speed

    def set_speed(self, v: float) -> None:
        with self._lock:
            self._reanchor()
            self._speed = max(0.01, float(v))

    def pause(self) -> None:
        with self._lock:
            self._reanchor()
            self.paused = True

    def resume(self) -> None:
        with self._lock:
            self._reanchor()
            self.paused = False

    def stop(self) -> None:
        self.stopped = True

    def view_time(self) -> float:
        """Time the viewer should show: the view clock, but never ahead of what has been computed."""
        with self._lock:
            vt = self._vt()
        try:
            return min(vt, self.peek())
        except Exception:
            return vt

    # ---- pacing
    def step(self):
        nxt = self.peek()
        while nxt != float("inf"):
            if self.stopped:
                raise Stopped()
            with self._lock:
                vt, sp, paused = self._vt(), self._speed, self.paused
                if not paused and nxt < vt:                         # the computer is the bottleneck: the view follows
                    self._reanchor(nxt)
                    vt = nxt
            ahead = nxt - vt - self.lookahead * sp
            if not paused and ahead <= 0:
                break
            time.sleep(0.02 if paused else min(0.02, max(0.001, ahead / sp)))
        super().step()
