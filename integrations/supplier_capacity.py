"""Shared supplier admission budgets and workspace-scoped evidence policy.

Postgres serializes admissions per provider across API replicas. Admissions
are conservatively counted even if a process exits before sending HTTP.
"""
from __future__ import annotations

import hashlib
import os
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta

_SCOPE = ContextVar("supplier_workspace_scope", default=None)
# Internal safety budgets, not claims about vendor entitlements.
_DEFAULT_DAILY = {"digikey": 1000, "mouser": 20000, "newark": 1000}


@contextmanager
def workspace_scope(workspace: str, workload: str = "interactive"):
    workspace = str(workspace or "").strip()
    if not workspace or workload not in {"interactive", "monitoring", "background"}:
        raise ValueError("A workspace and valid supplier workload are required.")
    token = _SCOPE.set((workspace, workload))
    try:
        yield
    finally:
        _SCOPE.reset(token)


def current_scope():
    return _SCOPE.get()


def evidence_scope(provider: str):
    """Never reuse an unscoped entry or share tenants without explicit approval."""
    scope = current_scope()
    if not scope:
        return None
    name = "".join(c for c in provider.upper() if c.isalnum())
    if os.getenv(f"CADIVOR_{name}_CROSS_WORKSPACE_CACHE_APPROVED", "") == "1":
        return "approved-shared"
    return "workspace:" + hashlib.sha256(scope[0].encode()).hexdigest()


def daily_budget(provider: str, admin_cap=None):
    """An admin cap can lower, never raise, the configured provider allowance."""
    name = provider.upper()
    raw = os.getenv(f"CADIVOR_{name}_DAILY_REQUEST_BUDGET")
    approved = int(raw) if raw is not None else _DEFAULT_DAILY.get(provider.casefold())
    if approved is not None and approved < 1:
        raise ValueError("Supplier daily budget must be positive.")
    if admin_cap is not None:
        return min(approved, int(admin_cap)) if approved is not None else int(admin_cap)
    return approved


def interactive_limit(cap):
    # Keep 10% available for opted-in monitoring, including near the daily limit.
    return max(0, cap - max(1, (cap + 9) // 10)) if cap is not None else None


def ensure_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supplier_capacity (
        provider text PRIMARY KEY, day date NOT NULL, admitted bigint NOT NULL DEFAULT 0,
        next_at timestamptz NOT NULL DEFAULT now())""")
    conn.execute("""ALTER TABLE cadivor_supplier_capacity
        ADD COLUMN IF NOT EXISTS quota_remaining bigint,
        ADD COLUMN IF NOT EXISTS quota_observed_at timestamptz,
        ADD COLUMN IF NOT EXISTS quota_reset_at timestamptz""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supplier_admissions (
        id text PRIMARY KEY, provider text NOT NULL, workspace text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        expires_at timestamptz NOT NULL)""")
    conn.execute("""CREATE INDEX IF NOT EXISTS cadivor_supplier_admissions_provider
        ON cadivor_supplier_admissions(provider, expires_at)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supplier_fairness (
        provider text NOT NULL, workspace text NOT NULL, last_served timestamptz NOT NULL,
        PRIMARY KEY(provider, workspace))""")


def _workspace_key():
    scope = current_scope()
    return hashlib.sha256(scope[0].encode()).hexdigest() if scope else "system"


def _admission_attempt(state, provider, ticket, workspace, workload, interval, register):
    """Return (decision, delay). All decisions use the database clock and lock."""
    with state.query_connection() as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('cadivor-capacity:' || %s, 0))", (provider,))
        now, day = conn.execute(
            "SELECT clock_timestamp(), (clock_timestamp() AT TIME ZONE 'UTC')::date"
        ).fetchone()
        if register:
            conn.execute("DELETE FROM cadivor_supplier_admissions WHERE provider=%s AND expires_at <= clock_timestamp()", (provider,))
            conn.execute("""INSERT INTO cadivor_supplier_admissions (id,provider,workspace,expires_at)
                VALUES (%s,%s,%s,clock_timestamp() + interval '90 seconds')""", (ticket, provider, workspace))
        else:
            conn.execute("""UPDATE cadivor_supplier_admissions SET expires_at=clock_timestamp() + interval '90 seconds'
                WHERE id=%s""", (ticket,))
        # Seed from existing usage when deploying mid-day so the budget cannot
        # restart at zero. Subsequent reservations are counted atomically here.
        conn.execute("""INSERT INTO cadivor_supplier_capacity(provider,day,admitted,next_at)
            SELECT %s,%s,coalesce(sum(requests),0),clock_timestamp()
            FROM cadivor_supplier_usage WHERE provider=%s AND bucket >= (%s::date::timestamp AT TIME ZONE 'UTC')
            ON CONFLICT (provider) DO NOTHING""", (provider, day, provider, day))
        row = conn.execute("SELECT day,admitted,next_at,quota_remaining,quota_observed_at,quota_reset_at FROM cadivor_supplier_capacity WHERE provider=%s", (provider,)).fetchone()
        if row[0] != day:
            conn.execute("UPDATE cadivor_supplier_capacity SET day=%s, admitted=0 WHERE provider=%s", (day, provider))
            used = 0
        else:
            used = int(row[1])
        cap_row = conn.execute("SELECT daily_cap FROM cadivor_supplier_limits WHERE provider=%s", (provider,)).fetchone()
        cap = daily_budget(provider, cap_row[0] if cap_row else None)
        limit = cap if workload == "monitoring" else interactive_limit(cap)
        if limit is not None and used >= limit:
            conn.execute("DELETE FROM cadivor_supplier_admissions WHERE id=%s", (ticket,))
            return "daily_budget", 0
        # Treat observed provider quota as an additional ceiling. Never replenish
        # from an out-of-order response within the same provider window.
        quota_remaining, observed, reset = row[3:6]
        fresh = observed and observed > now - timedelta(hours=24) and (not reset or reset > now)
        header = conn.execute("""SELECT remaining, observed_at, reset_at FROM cadivor_supplier_headers
            WHERE provider=%s AND observed_at > clock_timestamp() - interval '24 hours'
            AND (reset_at IS NULL OR reset_at > clock_timestamp())""", (provider,)).fetchone()
        if header and (not observed or header[1] > observed):
            new_window = not fresh
            quota_remaining = int(header[0]) if new_window or quota_remaining is None else min(int(quota_remaining), int(header[0]))
            observed, reset = header[1], header[2]
            fresh = True
            conn.execute("""UPDATE cadivor_supplier_capacity SET quota_remaining=%s, quota_observed_at=%s,
                quota_reset_at=%s WHERE provider=%s""", (quota_remaining, observed, reset, provider))
        if fresh and quota_remaining is not None and quota_remaining <= 0:
            conn.execute("DELETE FROM cadivor_supplier_admissions WHERE id=%s", (ticket,))
            return "provider_quota", 0
        # Least-recently-served workspace wins among currently waiting callers.
        winner = conn.execute("""SELECT a.id FROM cadivor_supplier_admissions a
            LEFT JOIN cadivor_supplier_fairness f ON f.provider=a.provider AND f.workspace=a.workspace
            WHERE a.provider=%s AND a.expires_at > clock_timestamp()
            ORDER BY f.last_served ASC NULLS FIRST, a.created_at, a.id LIMIT 1""", (provider,)).fetchone()
        delay = max(0.0, (row[2] - now).total_seconds())
        if not winner or winner[0] != ticket or delay > 0:
            return "wait", min(1.0, max(0.05, delay))
        conn.execute("""UPDATE cadivor_supplier_capacity SET admitted=admitted+1,
            next_at=clock_timestamp() + %s * interval '1 second',
            quota_remaining=CASE WHEN %s AND quota_remaining IS NOT NULL THEN greatest(0,quota_remaining-1) ELSE quota_remaining END
            WHERE provider=%s""", (interval, bool(fresh), provider))
        conn.execute("""INSERT INTO cadivor_supplier_fairness(provider,workspace,last_served)
            VALUES (%s,%s,clock_timestamp()) ON CONFLICT(provider,workspace)
            DO UPDATE SET last_served=EXCLUDED.last_served""", (provider, workspace))
        conn.execute("DELETE FROM cadivor_supplier_admissions WHERE id=%s", (ticket,))
        return "admitted", 0


def admit(state, provider, interval, seconds=60):
    """Wait fairly for capacity. Local development retains its existing pacer."""
    if not hasattr(state, "query_connection"):
        return "admitted"
    provider = provider.casefold()
    scope = current_scope()
    workload = scope[1] if scope else "interactive"
    ticket, workspace = str(uuid.uuid4()), _workspace_key()
    deadline = time.monotonic() + max(0, seconds)
    registered = False
    try:
        while True:
            decision, delay = _admission_attempt(state, provider, ticket, workspace, workload, interval, not registered)
            registered = True
            if decision != "wait":
                return decision
            if time.monotonic() + delay > deadline:
                return "queue_timeout"
            time.sleep(delay)
    finally:
        if registered:
            try:
                with state.query_connection() as conn:
                    conn.execute("DELETE FROM cadivor_supplier_admissions WHERE id=%s", (ticket,))
            except Exception:
                # Expired tickets are cleaned up by subsequent admissions.
                import logging
                logging.getLogger(__name__).warning("Could not remove supplier admission ticket", exc_info=True)
