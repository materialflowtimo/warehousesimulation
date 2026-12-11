"""Plug-in points for algorithms that live outside this package (e.g. ware_ops_algos, own research code).

An external algorithm is a plain Python function given as a dotted path `"package.module:function"`; extra YAML
parameters are passed on as keyword arguments. Nothing is imported until the strategy is created, so the package
works without the external library.

    routing:      {name: external, function: "my_pkg.routes:solve", ...}
                  function(sim, start, stops, **params) -> the same stops in tour order
                  (stops: [(slot, sku, qty, order_id)], start: node index)
    dispatching:  {name: external, function: "my_pkg.sched:select", ...}
                  function(sim, worker, tasks, **params) -> one of `tasks` (the task the worker does next)
    batching:     release {name: pick_list, batch_method: "external:my_pkg.batch:group", batch_size: 4}
                  function(sim, orders, batch_size, **params) -> list of groups; a group is a list of order ids
                  (see PickList in release.py; orders = waiting order dicts in list order)

See docs/external_algorithms.md for the data an adapter needs (warehousesim.integrations.ware_ops exports it)."""
from __future__ import annotations

import importlib
from typing import Callable

from .base import DispatchingRule, PickRouting, register


def load_callable(path: str) -> Callable:
    """'package.module:function' -> the function. Raises a readable error if it cannot be found."""
    if not isinstance(path, str) or ":" not in path:
        raise ValueError(f"external function must look like 'package.module:function', got {path!r}")
    module, _, name = path.partition(":")
    try:
        fn = getattr(importlib.import_module(module), name)
    except ImportError as e:
        raise ImportError(f"cannot import '{module}' for external algorithm '{path}': {e}") from e
    except AttributeError as e:
        raise ImportError(f"module '{module}' has no function '{name}'") from e
    if not callable(fn):
        raise TypeError(f"'{path}' is not callable")
    return fn


@register("routing", "external")
class ExternalRouting(PickRouting):
    def __init__(self, function: str, **params):
        self.fn, self.params = load_callable(function), params

    def order(self, sim, start, stops):
        out = list(self.fn(sim, start, list(stops), **self.params))
        if sorted(map(id, out)) != sorted(map(id, stops)):     # must be a permutation of the given stops
            raise ValueError("external routing must return every given stop exactly once")
        return out


@register("dispatching", "external")
class ExternalDispatching(DispatchingRule):
    def __init__(self, function: str, **params):
        self.fn, self.params = load_callable(function), params

    def select(self, sim, worker, tasks):
        task = self.fn(sim, worker, list(tasks), **self.params)
        if not any(task is t for t in tasks):
            raise ValueError("external dispatching must return one of the offered tasks")
        return task
