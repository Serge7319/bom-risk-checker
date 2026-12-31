"""Per-analysis supplier counters. No credentials, MPNs or response bodies are recorded."""
from __future__ import annotations

import copy
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar, copy_context

_COLLECTOR = ContextVar("supplier_telemetry", default=None)
_STAGE = ContextVar("supplier_telemetry_stage", default="unspecified")
_DEFERRALS = ContextVar("supplier_lookup_deferrals", default=None)


@contextmanager
def capture_deferrals():
    """Collect local deferrals for one BOM identity across nested workers."""
    reasons = []
    token = _DEFERRALS.set(reasons)
    try:
        yield reasons
    finally:
        _DEFERRALS.reset(token)


def capturing_deferrals():
    return _DEFERRALS.get() is not None


def replay_deferrals(reasons):
    """Associate a prefetched lookup's deferrals with its BOM identity."""
    current = _DEFERRALS.get()
    if current is not None:
        current.extend(reasons)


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
            result = copy.deepcopy(self.data)
        result["deferred_requests"] = sum(
            int(counts.get("locally_deferred") or 0)
            for stages in result.get("providers", {}).values()
            for counts in stages.values()
        )
        return result

    def quota_reset(self, provider, details):
        with self.lock:
            resets = self.data.setdefault("provider_quota_resets", {})
            previous = resets.get(str(provider))
            if not previous or details["reset_at"] > previous["reset_at"]:
                resets[str(provider)] = dict(details)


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
    if name in {"locally_deferred", "lookup_local_queue", "lookup_local_cooldown"}:
        reasons = _DEFERRALS.get()
        if reasons is not None:
            reasons.append(str(provider))
    collector = _COLLECTOR.get()
    if collector:
        collector.event(provider, name, status)


def quota_reset(provider, details):
    collector = _COLLECTOR.get()
    if collector:
        collector.quota_reset(provider, details)


def primary_bom_counts(rows, unique_identities):
    """Record identity counts without storing part numbers or manufacturer names."""
    collector = _COLLECTOR.get()
    if collector:
        with collector.lock:
            collector.data["primary_bom"] = {
                "rows": int(rows), "unique_identities": int(unique_identities),
                "duplicate_rows": int(rows - unique_identities),
            }


def submit(executor, function, *args, **kwargs):
    """ThreadPoolExecutor does not automatically propagate context variables."""
    return executor.submit(copy_context().run, function, *args, **kwargs)
