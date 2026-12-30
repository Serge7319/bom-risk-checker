"""Shared supplier coordination.

Postgres coordinates requests across API replicas when the workspace database is
configured. Local development uses the same interface with process-local state.
Only validated lookup payloads enter the evidence cache. Provider cooldowns are
separate from that cache and never turn errors into stock observations.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from queue import Empty, LifoQueue
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from integrations import supplier_telemetry as telemetry

_LOG = logging.getLogger(__name__)
_TTL = 12 * 60 * 60
_NEWARK_MAX_TTL = 48 * 60 * 60


def supplier_cache_ttl(provider):
    """Mouser responses are transient unless written storage rights are recorded."""
    name = str(provider).strip().casefold()
    if name == "mouser" and os.getenv("CADIVOR_MOUSER_CACHE_APPROVED") != "1":
        return 0
    return min(_TTL, _NEWARK_MAX_TTL) if name == "newark" else _TTL

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY: set[str] = set()
_LAST_PRUNE: dict[str, float] = {}
_PRIMARY_EXACT: ContextVar[bool] = ContextVar("supplier_primary_exact", default=False)
_CACHE_BYPASS: ContextVar[bool] = ContextVar("supplier_cache_bypass", default=False)
_LIVE_PREVIEW: ContextVar[bool] = ContextVar("supplier_live_preview", default=False)


@contextmanager
def supplier_live_preview():
    """Permit transient display only. No provider evidence is cached."""
    token = _LIVE_PREVIEW.set(True)
    try:
        yield
    finally:
        _LIVE_PREVIEW.reset(token)


def live_preview_active():
    return _LIVE_PREVIEW.get()


@contextmanager
def supplier_primary_query_only():
    """Use one exact submitted MPN per provider during the primary BOM stage."""
    token = _PRIMARY_EXACT.set(True)
    try:
        yield
    finally:
        _PRIMARY_EXACT.reset(token)


def primary_query_only():
    return _PRIMARY_EXACT.get()


@contextmanager
def supplier_cache_bypass():
    """Explicit refreshes read the provider again and update successful evidence."""
    token = _CACHE_BYPASS.set(True)
    try:
        yield
    finally:
        _CACHE_BYPASS.reset(token)


_DEADLINE: ContextVar[float | None] = ContextVar("supplier_deadline", default=None)
_POOL_LOCK = threading.Lock()
_QUERY_POOLS: dict[tuple[int, str], tuple[LifoQueue, threading.BoundedSemaphore]] = {}
_GATE_LOCK = threading.Lock()
_PRIMARY_GATES: dict[tuple[int, str], threading.Lock] = {}


class SupplierLocalDeferred(RuntimeError):
    """A request was deferred locally without contacting the provider."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@contextmanager
def _primary_provider_gate(state, provider):
    """Serialize local pacing reservations during BOM runs.

    The shared database remains the authority across processes. This gate
    prevents local workers from racing for every pacing slot and timing out
    while an otherwise healthy provider is accepting requests.
    """
    if not primary_query_only():
        yield
        return
    key = (os.getpid(), provider.casefold())
    with _GATE_LOCK:
        gate = _PRIMARY_GATES.setdefault(key, threading.Lock())
    remaining = supplier_seconds_remaining()
    queue_timeout = min(65.0, max(30.0, provider_interval(provider) * 24 + 5))
    timeout = min(queue_timeout, remaining) if remaining is not None else queue_timeout
    if not gate.acquire(timeout=timeout):
        _event(state, provider, "locally_deferred")
        _event(state, provider, "deferred_queue_timeout")
        raise SupplierLocalDeferred("queue_timeout", f"{provider} local queue timed out")
    try:
        yield
    finally:
        gate.release()


@contextmanager
def supplier_time_budget(seconds: float):
    """Bound supplier waits and HTTP timeouts for a discovery operation."""
    deadline = time.monotonic() + max(0, seconds)
    previous = _DEADLINE.get()
    token = _DEADLINE.set(min(previous, deadline) if previous is not None else deadline)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


def supplier_seconds_remaining() -> float | None:
    deadline = _DEADLINE.get()
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Supplier discovery time budget exceeded")
    return remaining


@contextmanager
def supplier_slot(semaphore):
    """Wait for a local worker slot within the current supplier budget."""
    remaining = supplier_seconds_remaining()
    acquired = semaphore.acquire() if remaining is None else semaphore.acquire(timeout=remaining)
    if not acquired:
        raise TimeoutError("Supplier discovery time budget exceeded waiting for a worker")
    try:
        yield
    finally:
        semaphore.release()


def _key(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def retry_after_seconds(headers, default: float = 2.0) -> float:
    raw = (headers or {}).get("Retry-After") or (headers or {}).get("retry-after")
    if raw is None:
        return default
    try:
        value = float(raw)
        return max(0.0, min(value, 604800.0)) if math.isfinite(value) else default
    except (TypeError, ValueError):
        try:
            date = parsedate_to_datetime(str(raw))
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return default


def provider_interval(provider: str) -> float:
    name = "".join(c for c in provider.upper() if c.isalnum())
    default = "1.8" if name == "DIGIKEY" else "0.48" if name == "MOUSER" else "2"
    raw = os.getenv(f"CADIVOR_{name}_REQUESTS_PER_SECOND", default)
    try:
        rate = float(raw)
        if not 0 < rate <= 100:
            raise ValueError()
    except ValueError:
        raise ValueError(f"Invalid rate configuration for {name}") from None
    # DigiKey Product Information publishes 120 requests/minute. Leave
    # headroom below that quota; response headers can still defer requests.
    # Mouser publishes 30 Search API calls/minute. Leave a small margin
    # and enforce the ceiling even if an older deployment sets a higher rate.
    ceiling = {"DIGIKEY": 1.8, "MOUSER": 0.48}.get(name, rate)
    return 1.0 / min(rate, ceiling)


class LocalState:
    def __init__(self):
        self.guard = threading.Lock()
        self.values = {}
        self.next_at = {}
        self.locks = {}
        self.failures = {}
        self.quota_resets = {}
        self.local_until = {}
        self.provider_until = {}

    def get(self, key):
        with self.guard:
            item = self.values.get(key)
            if item and item[0] > time.monotonic():
                return json.loads(item[1])
            self.values.pop(key, None)
        return None

    def put(self, key, value, ttl):
        with self.guard:
            now = time.monotonic()
            if len(self.values) >= 4096:
                self.values = {k: v for k, v in self.values.items() if v[0] > now}
                if len(self.values) >= 4096:
                    self.values.pop(next(iter(self.values)))
            self.values[key] = (now + ttl, json.dumps(value))

    @contextmanager
    def flight(self, key, timeout):
        with self.guard:
            lock, count = self.locks.get(key, (threading.Lock(), 0))
            self.locks[key] = (lock, count + 1)
        acquired = lock.acquire(timeout=timeout)
        try:
            if not acquired:
                raise TimeoutError("Supplier lookup is already in progress")
            yield
        finally:
            if acquired:
                lock.release()
            with self.guard:
                _, count = self.locks[key]
                if count == 1:
                    del self.locks[key]
                else:
                    self.locks[key] = (lock, count - 1)

    def reserve(self, provider, interval):
        with self.guard:
            now = time.monotonic()
            delay = max(self.next_at.get(provider, 0), self.local_until.get(provider, 0)) - now
            if delay <= 0:
                self.next_at[provider] = now + interval
                return 0.0
            return delay

    def cooldown(self, provider):
        with self.guard:
            return max(0, max(self.next_at.get(provider, 0), self.local_until.get(provider, 0)) - time.monotonic())

    def defer(self, provider, seconds):
        with self.guard:
            until = time.monotonic() + seconds
            self.next_at[provider] = max(self.next_at.get(provider, 0), until)
            self.provider_until[provider] = max(self.provider_until.get(provider, 0), until)

    def defer_local(self, provider, seconds):
        with self.guard:
            self.local_until[provider] = max(self.local_until.get(provider, 0), time.monotonic() + seconds)

    def record_quota_reset(self, provider, details):
        with self.guard:
            previous = self.quota_resets.get(provider)
            if not previous or details["reset_at"] > previous["reset_at"]:
                self.quota_resets[provider] = dict(details)

    def quota_status(self, provider):
        with self.guard:
            now = time.monotonic()
            delay = max(0, max(self.next_at.get(provider, 0), self.local_until.get(provider, 0)) - now)
            cooldown = max(0, max(self.provider_until.get(provider, 0), self.local_until.get(provider, 0)) - now)
            wall_now = datetime.now(timezone.utc)
            return {"retry_at": (wall_now + timedelta(seconds=delay)).isoformat() if delay > 2 else None,
                    "cooldown_until": (wall_now + timedelta(seconds=cooldown)).isoformat() if cooldown > 0 else None,
                    **self.quota_resets.get(provider, {})}

    def failure_count(self, provider, failed):
        with self.guard:
            count = self.failures.get(provider, 0) + 1 if failed else 0
            self.failures[provider] = count
            return count


class PostgresState:
    def __init__(self, dsn):
        self.dsn = dsn

    def connect(self):
        import psycopg
        return psycopg.connect(self.dsn, autocommit=True, connect_timeout=5)

    @contextmanager
    def query_connection(self):
        """Reuse bounded autocommit connections for short coordination queries.

        Advisory-lock flights retain their own connections while HTTP is in
        progress, so nested pacing queries cannot exhaust this pool.
        """
        key = (os.getpid(), self.dsn)
        with _POOL_LOCK:
            pool, slots = _QUERY_POOLS.setdefault(key, (LifoQueue(), threading.BoundedSemaphore(8)))
        remaining = supplier_seconds_remaining()
        if not slots.acquire(timeout=min(5, remaining) if remaining is not None else 5):
            raise TimeoutError("Supplier database connection pool is busy")
        conn = None
        try:
            try:
                conn = pool.get_nowait()
            except Empty:
                pass
            if conn is None or conn.closed or conn.broken:
                conn = self.connect()
            yield conn
        except BaseException:
            if conn is not None:
                conn.close()
            raise
        else:
            if conn is not None:
                if conn.closed or conn.broken:
                    conn.close()
                else:
                    pool.put_nowait(conn)
        finally:
            slots.release()

    def ensure(self):
        with _SCHEMA_LOCK:
            if self.dsn in _SCHEMA_READY:
                return
            with self.connect() as conn, conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(1748293101)")
                conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supplier_cache (
                    cache_key text PRIMARY KEY, payload jsonb NOT NULL, expires_at timestamptz NOT NULL)""")
                conn.execute("CREATE INDEX IF NOT EXISTS cadivor_supplier_cache_expiry ON cadivor_supplier_cache (expires_at)")
                conn.execute("DELETE FROM cadivor_supplier_cache WHERE expires_at < clock_timestamp()")
                if os.getenv("CADIVOR_MOUSER_CACHE_APPROVED") != "1":
                    # Remove identifiable legacy Mouser entries from the transient cache.
                    # Unlabelled legacy keys are never read by the new Mouser path.
                    conn.execute("""DELETE FROM cadivor_supplier_cache WHERE jsonb_path_exists(
                        payload, '$.** ? (@.source == "Mouser" || @.supplier == "Mouser" || @.Supplier == "Mouser")'
                    )""")
                conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supplier_pacing (
                    provider text PRIMARY KEY, next_at timestamptz NOT NULL)""")
                conn.execute("ALTER TABLE cadivor_supplier_pacing ADD COLUMN IF NOT EXISTS failures integer NOT NULL DEFAULT 0")
                conn.execute("""ALTER TABLE cadivor_supplier_pacing
                    ADD COLUMN IF NOT EXISTS quota_reset_at timestamptz,
                    ADD COLUMN IF NOT EXISTS quota_observed_at timestamptz,
                    ADD COLUMN IF NOT EXISTS quota_window text,
                    ADD COLUMN IF NOT EXISTS quota_source text,
                    ADD COLUMN IF NOT EXISTS local_until timestamptz,
                    ADD COLUMN IF NOT EXISTS provider_until timestamptz""")
                from integrations.supplier_health import ensure_tables
                ensure_tables(conn)
                from integrations.supplier_capacity import ensure_tables as ensure_capacity_tables
                ensure_capacity_tables(conn)
            _SCHEMA_READY.add(self.dsn)

    def get(self, key):
        with self.query_connection() as conn:
            row = conn.execute("SELECT payload FROM cadivor_supplier_cache WHERE cache_key=%s AND expires_at > clock_timestamp()", (key,)).fetchone()
            return row[0] if row else None

    def put(self, key, value, ttl):
        with self.query_connection() as conn:
            conn.execute("""INSERT INTO cadivor_supplier_cache VALUES (%s,%s::jsonb,clock_timestamp() + %s * interval '1 second')
                ON CONFLICT (cache_key) DO UPDATE SET payload=EXCLUDED.payload, expires_at=EXCLUDED.expires_at""",
                (key, json.dumps(value), ttl))
            with _SCHEMA_LOCK:
                now = time.monotonic()
                prune = now - _LAST_PRUNE.get(self.dsn, 0) > 300
                if prune:
                    _LAST_PRUNE[self.dsn] = now
            if prune:
                conn.execute("DELETE FROM cadivor_supplier_cache WHERE expires_at < clock_timestamp()")

    @contextmanager
    def flight(self, key, timeout):
        lock_id = int.from_bytes(bytes.fromhex(key[:16]), "big", signed=True)
        with self.connect() as conn:
            deadline = time.monotonic() + timeout
            while not conn.execute("SELECT pg_try_advisory_lock(%s)", (lock_id,)).fetchone()[0]:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Supplier lookup is already in progress")
                time.sleep(0.15)
            try:
                yield
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))

    def reserve(self, provider, interval):
        with self.query_connection() as conn:
            row = conn.execute("""INSERT INTO cadivor_supplier_pacing (provider, next_at) VALUES (%s, clock_timestamp() + %s * interval '1 second')
                ON CONFLICT (provider) DO UPDATE SET next_at=EXCLUDED.next_at
                WHERE cadivor_supplier_pacing.next_at <= clock_timestamp()
                AND (cadivor_supplier_pacing.local_until IS NULL OR cadivor_supplier_pacing.local_until <= clock_timestamp()) RETURNING next_at""", (provider, interval)).fetchone()
            if row:
                return 0.0
            row = conn.execute("SELECT greatest(0, extract(epoch FROM (greatest(next_at, local_until) - clock_timestamp()))) FROM cadivor_supplier_pacing WHERE provider=%s", (provider,)).fetchone()
            return float(row[0]) if row else 0.01

    def cooldown(self, provider):
        with self.query_connection() as conn:
            row = conn.execute("""SELECT greatest(0, extract(epoch FROM (greatest(next_at, local_until) - clock_timestamp())))
                FROM cadivor_supplier_pacing WHERE provider=%s""", (provider,)).fetchone()
            return float(row[0]) if row else 0

    def defer(self, provider, seconds):
        with self.query_connection() as conn:
            conn.execute("""INSERT INTO cadivor_supplier_pacing (provider, next_at, provider_until)
                VALUES (%s, clock_timestamp() + %s * interval '1 second', clock_timestamp() + %s * interval '1 second')
                ON CONFLICT (provider) DO UPDATE SET next_at=greatest(cadivor_supplier_pacing.next_at, EXCLUDED.next_at),
                provider_until=greatest(cadivor_supplier_pacing.provider_until, EXCLUDED.provider_until)""", (provider, seconds, seconds))

    def defer_local(self, provider, seconds):
        with self.query_connection() as conn:
            conn.execute("""INSERT INTO cadivor_supplier_pacing (provider, next_at, local_until)
                VALUES (%s, clock_timestamp(), clock_timestamp() + %s * interval '1 second')
                ON CONFLICT (provider) DO UPDATE SET local_until=greatest(cadivor_supplier_pacing.local_until, EXCLUDED.local_until)""",
                (provider, seconds))

    def record_quota_reset(self, provider, details):
        with self.query_connection() as conn:
            conn.execute("""UPDATE cadivor_supplier_pacing
                SET quota_reset_at=%s, quota_observed_at=%s, quota_window=%s, quota_source=%s
                WHERE provider=%s AND (quota_reset_at IS NULL OR quota_reset_at < %s)""",
                (details["reset_at"], details["observed_at"], details["window"],
                 details["source"], provider, details["reset_at"]))

    def quota_status(self, provider):
        with self.query_connection() as conn:
            row = conn.execute("""SELECT CASE WHEN greatest(next_at, local_until) > clock_timestamp() + interval '2 seconds'
                    THEN greatest(next_at, local_until) END, quota_reset_at, quota_observed_at, quota_window, quota_source,
                CASE WHEN greatest(provider_until, local_until) > clock_timestamp() THEN greatest(provider_until, local_until) END
                FROM cadivor_supplier_pacing WHERE provider=%s""", (provider,)).fetchone()
        if not row:
            return {}
        return {"retry_at": row[0].astimezone(timezone.utc).isoformat() if row[0] else None,
                "reset_at": row[1].astimezone(timezone.utc).isoformat() if row[1] else None,
                "observed_at": row[2].astimezone(timezone.utc).isoformat() if row[2] else None,
                "window": row[3], "source": row[4],
                "cooldown_until": row[5].astimezone(timezone.utc).isoformat() if row[5] else None}

    def failure_count(self, provider, failed):
        with self.query_connection() as conn:
            if not failed:
                conn.execute("UPDATE cadivor_supplier_pacing SET failures=0 WHERE provider=%s AND failures<>0", (provider,))
                return 0
            row = conn.execute("""INSERT INTO cadivor_supplier_pacing (provider, next_at, failures)
                VALUES (%s, clock_timestamp(), 1) ON CONFLICT (provider) DO UPDATE
                SET failures=least(cadivor_supplier_pacing.failures + 1, 16) RETURNING failures""", (provider,)).fetchone()
            return int(row[0])


_LOCAL = LocalState()


def shared_state():
    dsn = (os.getenv("CADIVOR_MIGRATION_DATABASE_URL") or "").strip()
    if not dsn:
        if os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_ENVIRONMENT_ID"):
            raise RuntimeError("Shared supplier coordination requires CADIVOR_MIGRATION_DATABASE_URL")
        return _LOCAL
    state = PostgresState(dsn)
    state.ensure()
    return state


def _event(state, provider, name, status=None):
    telemetry.event(provider, name, status)
    if name in {"http_requests", "cache_hit", "cache_miss", "cache_bypass", "rate_limited", "locally_deferred"}:
        from integrations.supplier_health import record_event
        record_event(state, provider, name)


def cached_supplier_operation(provider, namespace, arguments, operation, valid):
    """Single-flight successful provider responses without caching failures."""
    state = shared_state()
    ttl = supplier_cache_ttl(provider)
    if not ttl or live_preview_active():
        _event(state, provider, "cache_bypass")
        return operation()
    from integrations.supplier_capacity import evidence_scope
    scope = evidence_scope(provider)
    # Unscoped production callers cannot safely reuse another workspace's data.
    # Local development retains its isolated process/test cache.
    if scope is None:
        if hasattr(state, "query_connection"):
            _event(state, provider, "cache_bypass")
            return operation()
        scope = "local-development"
    # A new namespace prevents older Newark entries with an unknown TTL
    # from being read after the retention policy changes.
    version = "supplier-newark-48h-v1" if provider.casefold() == "newark" else "supplier-v4"
    key = _key(version, scope, provider.casefold(), namespace, arguments)
    bypass = _CACHE_BYPASS.get()
    cached = None if bypass else state.get(key)
    if cached is not None:
        _event(state, provider, "cache_hit")
        return cached
    remaining = supplier_seconds_remaining()
    with state.flight(key, min(65, remaining) if remaining is not None else 65):
        cached = None if bypass else state.get(key)
        if cached is not None:
            _event(state, provider, "cache_hit")
            return cached
        _event(state, provider, "cache_bypass" if bypass else "cache_miss")
        result = operation()
        if valid(result):
            try:
                state.put(key, result, ttl)
            except (TypeError, ValueError):
                _LOG.warning("Supplier result is not JSON serializable")
        return result


def cached_supplier_lookup(provider, mpn, manufacturer, operation, valid):
    return cached_supplier_operation(
        provider, "primary-exact-v1" if primary_query_only() else "exact",
        [str(mpn).strip().upper(), str(manufacturer).strip().casefold()],
        operation, valid,
    )


def supplier_http_request(provider, request, *args, **kwargs):
    """Pace each actual HTTP request, including catalog pagination and token calls."""
    state = shared_state()
    remaining = supplier_seconds_remaining()
    from integrations.supplier_capacity import admit
    interval = provider_interval(provider)
    # Do not consume admission budget while a known provider cooldown is active.
    if hasattr(state, "query_connection") and state.cooldown(provider.casefold()) > max(2.0, interval + 0.5):
        _event(state, provider, "locally_deferred")
        _event(state, provider, "deferred_cooldown")
        raise SupplierLocalDeferred("cooldown", f"{provider} rate limited; local cooldown active")
    decision = admit(state, provider, interval, min(60.0, remaining) if remaining is not None else 60.0)
    if decision != "admitted":
        _event(state, provider, "locally_deferred")
        _event(state, provider, "deferred_" + decision)
        raise SupplierLocalDeferred(decision, f"{provider} supplier capacity is unavailable ({decision})")
    # A shared advisory lock also limits in-flight DigiKey HTTP requests across
    # replicas. Exact and discovery calls use this same provider lock and clock.
    if provider.casefold() == "digikey":
        # Keep the cross-replica HTTP lock until response headers are read.
        # Acquire the local gate first so waiting workers do not exhaust
        # advisory-lock connections or time out after just two seconds.
        with _primary_provider_gate(state, provider):
            cooldown = state.cooldown("digikey")
            if cooldown > 2:
                _event(state, provider, "locally_deferred")
                _event(state, provider, "deferred_cooldown")
                raise SupplierLocalDeferred("cooldown", f"{provider} rate limited; retry after {math.ceil(cooldown)} seconds")
            remaining = supplier_seconds_remaining()
            lock_timeout = remaining if remaining is not None else (30 if primary_query_only() else 2)
            with state.flight(_key("supplier-http-slot", "digikey"), lock_timeout):
                return _paced_supplier_http_request(state, provider, request, *args, **kwargs)
    return _paced_supplier_http_request(state, provider, request, *args, **kwargs)


def _paced_supplier_http_request(state, provider, request, *args, **kwargs):
    interval = provider_interval(provider)
    # DigiKey already holds the same local gate across its HTTP lock.
    gate = nullcontext() if provider.casefold() == "digikey" else _primary_provider_gate(state, provider)
    with gate:
        # A long shared delay may be a provider cooldown. Never wait it out
        # or clear it here. Short pacing delays are safe to wait for.
        remaining_budget = supplier_seconds_remaining()
        normal_wait = max(2.0, interval + 0.5)
        deadline = time.monotonic() + (remaining_budget if remaining_budget is not None else normal_wait)
        while True:
            remaining = supplier_seconds_remaining()
            delay = state.reserve(provider.casefold(), interval)
            if not delay:
                break
            if (remaining_budget is None and delay > normal_wait) or time.monotonic() + delay > deadline:
                _event(state, provider, "locally_deferred")
                _event(state, provider, "deferred_shared_wait")
                raise SupplierLocalDeferred("shared_wait", f"{provider} rate limited; retry after {math.ceil(delay)} seconds")
            time.sleep(max(0.001, min(delay, 1.0, remaining if remaining is not None else 1.0)))
    remaining = supplier_seconds_remaining()
    if remaining is not None:
        timeout = kwargs.get("timeout")
        if isinstance(timeout, (int, float)) or timeout is None:
            kwargs["timeout"] = min(timeout, remaining) if timeout else remaining
    try:
        response = request(*args, **kwargs)
    except (TimeoutError, OSError):
        _event(state, provider, "transport_errors")
        failures = state.failure_count(provider.casefold(), True)
        state.defer_local(provider.casefold(), min(60, 2 ** min(failures, 6)))
        raise
    except Exception as exc:
        _event(state, provider, "transport_errors")
        # requests timeouts do not always inherit the built-in TimeoutError.
        if type(exc).__name__ in {"Timeout", "ReadTimeout", "ConnectTimeout"}:
            failures = state.failure_count(provider.casefold(), True)
            state.defer_local(provider.casefold(), min(60, 2 ** min(failures, 6)))
        raise
    finally:
        # Avoid a database telemetry write between reserving the paced
        # slot and actually starting the HTTP request.
        _event(state, provider, "http_requests")
    headers = getattr(response, "headers", None) or {}
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        _event(state, provider, "responses", status)
        if status == 429:
            _event(state, provider, "rate_limited")
    # A 403 is an access denial, not proof of rate limiting or a missing
    # part. Protect the shared provider for an hour and surface the status
    # for investigation rather than continuing a batch of rejected calls.
    if provider.casefold() == "mouser" and status in (401, 403):
        _event(state, provider, "access_denied")
        state.defer(provider.casefold(), 3600)
    if status in (429, 500, 502, 503, 504):
        failures = state.failure_count(provider.casefold(), True)
        delay = retry_after_seconds(headers, default=min(60, 2 ** min(failures, 6)))
        state.defer(provider.casefold(), delay)
    elif isinstance(status, int) and 200 <= status < 300:
        state.failure_count(provider.casefold(), False)
    if isinstance(headers, Mapping):
        from integrations.supplier_health import record_headers
        record_headers(state, provider, headers)
    # DigiKey publishes separate minute and daily quota windows in seconds.
    # Stop issuing calls when a successful response consumes the last slot.
    if provider.casefold() == "digikey" and isinstance(headers, Mapping):
        normalized = {str(k).casefold(): v for k, v in headers.items()}
        for remaining, reset in (("x-burstlimit-remaining", "x-burstlimit-reset"),
                                 ("x-ratelimit-remaining", "x-ratelimit-reset")):
            try:
                if int(normalized[remaining]) <= 0:
                    seconds = float(normalized[reset])
                    if math.isfinite(seconds) and seconds > 0:
                        state.defer(provider.casefold(), min(seconds, 604800.0))
                        now = datetime.now(timezone.utc)
                        reset_at = now + timedelta(seconds=min(seconds, 604800.0))
                        source = "reset_seconds"
                        raw_time = normalized.get(reset + "time")
                        if raw_time:
                            try:
                                parsed = parsedate_to_datetime(str(raw_time))
                                if parsed.tzinfo is None:
                                    parsed = parsed.replace(tzinfo=timezone.utc)
                                if parsed > now:
                                    reset_at, source = parsed.astimezone(timezone.utc), "reset_time_header"
                            except (TypeError, ValueError, OverflowError):
                                pass
                        details = {
                            "reset_at": reset_at.isoformat(), "observed_at": now.isoformat(),
                            "window": "burst" if "burst" in remaining else "daily", "source": source,
                        }
                        try:
                            state.record_quota_reset(provider.casefold(), details)
                        except Exception:
                            _LOG.warning("Could not persist supplier quota reset metadata")
                        telemetry.quota_reset(provider, details)
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
    return response


def clear_local_cache():
    """Clear development state without touching shared production evidence."""
    global _LOCAL
    _LOCAL = LocalState()
