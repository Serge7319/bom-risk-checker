"""Per-analysis supplier counters. No credentials, MPNs or response bodies are recorded."""
from __future__ import annotations

import copy
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar, copy_context

_COLLECTOR = ContextVar("supplier_telemetry", default=None)
_STAGE = ContextVar("supplier_telemetry_stage", default="unspecified")


class SupplierTelemetry:
    def __init__(self, previous=None):
        self.lock = threading.Lock()
        self.data = copy.deepcopy(previous or {"providers": {}, "stage_ms": {}})

    def event(self, provider, event, status=None):
        stage = _STAGE.get()
        with self.lock:
            entry = self.data.setdefault("providers", {}).setdefault(str(provider), {})
            counts = entry.setdefault(stage, {})
            counts[event] = counts.get(event, 0) + 1
            if status is not None:
                statuses = counts.setdefault("http_status", {})
                key = str(status)
                statuses[key] = statuses.get(key, 0) + 1

    def elapsed(self, stage, milliseconds):
        with self.lock:
            times = self.data.setdefault("stage_ms", {})
            times[stage] = times.get(stage, 0) + round(milliseconds, 2)

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.data)


@contextmanager
def collect(collector):
    token = _COLLECTOR.set(collector)
    try:
        yield collector
    finally:
        _COLLECTOR.reset(token)


@contextmanager
def stage(name):
    token = _STAGE.set(name)
    started = time.monotonic()
    try:
        yield
    finally:
        collector = _COLLECTOR.get()
        if collector:
            collector.elapsed(name, (time.monotonic() - started) * 1000)
        _STAGE.reset(token)


def event(provider, name, status=None):
    collector = _COLLECTOR.get()
    if collector:
        collector.event(provider, name, status)


def submit(executor, function, *args, **kwargs):
    """ThreadPoolExecutor does not automatically propagate context variables."""
    return executor.submit(copy_context().run, function, *args, **kwargs)
