"""Named, independent RNG streams (common random numbers for fair strategy comparison)."""
from __future__ import annotations

import hashlib

import numpy as np


class RngStreams:
    def __init__(self, seed: int):
        self.seed = seed
        self._streams: dict[str, np.random.Generator] = {}

    def get(self, name: str) -> np.random.Generator:
        if name not in self._streams:
            h = int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big")
            self._streams[name] = np.random.default_rng([self.seed, h])
        return self._streams[name]
