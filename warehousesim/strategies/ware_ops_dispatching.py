"""Dispatching with the scheduling rules of `ware_ops_algos` (Python 3.13 + library).

    dispatching: {name: ware_ops, rule: edd}      # fifo | spt | lpt | edd | erd | ms | mdd | edd_spt

The library's priority rules rate "jobs" (a pick tour): when a walker becomes free it takes the open pick task with the
best priority. The job's processing time is estimated as walking time (worker -> stops -> packing area, in order given)
plus `time_per_pick` seconds per stop; release time = creation of the task; due date = earliest due date of its orders.
Other task kinds (putaway, replenish, pack, ...) are served first-come-first-served, after the pick tasks
(`picks_first: false` = the other way round)."""
from __future__ import annotations

import importlib

from .base import DispatchingRule, register

RULES = {"fifo": "FIFOScheduling", "spt": "SPTScheduling", "lpt": "LPTScheduling", "edd": "EDDScheduling",
         "erd": "ERDScheduling", "ms": "MSScheduling", "mdd": "MDDScheduling", "edd_spt": "EDDThenSPTScheduling"}


@register("dispatching", "ware_ops")
class WareOpsDispatching(DispatchingRule):
    def __init__(self, rule: str = "fifo", time_per_pick: float = 15.0, picks_first: bool = True):
        if rule not in RULES:
            raise ValueError(f"unknown ware_ops dispatching rule '{rule}', have {sorted(RULES)}")
        from ..integrations.ware_ops import require_library
        require_library()
        mod = importlib.import_module("ware_ops_algos.algorithms.scheduling.scheduling")
        from ware_ops_algos.domain_models import Resource, Resources
        from ware_ops_algos.domain_models.resources.models import ResourceType
        res = Resources(tpe=ResourceType.HUMAN, resources=[Resource(id=0, speed=1.0, time_per_pick=time_per_pick,
                                                                    tour_setup_time=0.0)])
        self.scheduler = getattr(mod, RULES[rule])(res)
        self.rule, self.time_per_pick, self.picks_first = rule, float(time_per_pick), bool(picks_first)

    def _job(self, sim, worker, task, idx):
        from ware_ops_algos.algorithms.algorithm_interfaces import Job
        lay, D = sim.layout, sim.layout.D
        stops = task.payload.get("stops") or []
        nodes = [int(lay.slot_node[s[0]]) for s in stops] or [task.node]
        dist, cur = 0.0, worker.node
        for n in nodes:
            dist += D[cur, n]
            cur = n
        dist += D[cur, lay.PACK]
        return Job(job_id=idx, processing_time=dist / max(worker.speed, 1e-9) + self.time_per_pick * len(nodes),
                   release_time=float(task.created), due_date=float(task.due), n_picks=len(nodes))

    def select(self, sim, worker, tasks):
        picks = [t for t in tasks if t.kind == "pick"]
        other = [t for t in tasks if t.kind != "pick"]
        order = (picks, other) if self.picks_first else (other, picks)
        for pool in order:
            if not pool:
                continue
            if pool is other:
                return min(pool, key=lambda t: t.created)
            jobs = {i: t for i, t in enumerate(pool)}
            best = min(jobs, key=lambda i: (self.scheduler._priority(self._job(sim, worker, jobs[i], i)), i))
            return jobs[best]
