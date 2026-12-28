"""Durable, aggregate supplier health. No credentials or part identifiers are stored."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

LOG = logging.getLogger(__name__)
PROVIDERS = ("digikey", "mouser", "newark")
_COLUMNS = {
    "http_requests": "requests", "cache_hit": "hits", "cache_miss": "misses",
    "cache_bypass": "misses", "rate_limited": "rate_limits", "locally_deferred": "deferred",
}
_MAINTENANCE_LOCK = threading.Lock()
_LAST_MAINTENANCE: dict[str, float] = {}


def ensure_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supplier_usage (
        provider text NOT NULL, bucket timestamptz NOT NULL,
        requests bigint NOT NULL DEFAULT 0, hits bigint NOT NULL DEFAULT 0,
        misses bigint NOT NULL DEFAULT 0, rate_limits bigint NOT NULL DEFAULT 0,
        deferred bigint NOT NULL DEFAULT 0, PRIMARY KEY (provider, bucket))""")
    conn.execute("CREATE INDEX IF NOT EXISTS cadivor_supplier_usage_bucket ON cadivor_supplier_usage (bucket)")
    conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supplier_headers (
        provider text PRIMARY KEY, quota_limit bigint NOT NULL, remaining bigint NOT NULL,
        reset_at timestamptz, observed_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supplier_limits (
        provider text PRIMARY KEY, daily_cap bigint NOT NULL CHECK (daily_cap > 0),
        updated_by text NOT NULL, updated_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
    conn.execute("""CREATE TABLE IF NOT EXISTS cadivor_supplier_admin_audit (
        id bigserial PRIMARY KEY, provider text NOT NULL, action text NOT NULL,
        actor text NOT NULL, details jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp())""")


def record_event(state, provider, event):
    """Count across workers. Observability failures must never block a supplier lookup."""
    provider = str(provider).casefold()
    column = _COLUMNS.get(event)
    if provider not in PROVIDERS or not column or not hasattr(state, "query_connection"):
        return
    try:
        with state.query_connection() as conn:
            conn.execute(f"""INSERT INTO cadivor_supplier_usage (provider, bucket, {column})
                VALUES (%s, date_trunc('minute', clock_timestamp()), 1)
                ON CONFLICT (provider, bucket) DO UPDATE SET {column}=cadivor_supplier_usage.{column}+1""",
                (provider,))
        # Keep the minute aggregates bounded. Each process prunes at most hourly.
        with _MAINTENANCE_LOCK:
            now = time.monotonic()
            prune = now - _LAST_MAINTENANCE.get(state.dsn, 0) > 3600
            if prune:
                _LAST_MAINTENANCE[state.dsn] = now
        if prune:
            with state.query_connection() as conn:
                conn.execute("DELETE FROM cadivor_supplier_usage WHERE bucket < clock_timestamp() - interval '8 days'")
    except Exception:  # noqa: BLE001
        LOG.warning("Supplier usage telemetry write failed", exc_info=True)


def parse_headers(headers: Mapping):
    """Read the standard rate-limit pair. Reset is optional and never guessed for other providers."""
    values = {str(k).casefold(): str(v).strip() for k, v in headers.items()}
    try:
        limit = int(values["x-ratelimit-limit"])
        remaining = int(values["x-ratelimit-remaining"])
        if not 0 < limit <= 9_000_000_000_000_000_000 or not 0 <= remaining <= limit:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    reset_at = None
    raw = values.get("x-ratelimit-resettime")
    if raw:
        try:
            parsed = parsedate_to_datetime(raw)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            reset_at = parsed.astimezone(timezone.utc)
        except (ValueError, TypeError, OverflowError):
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if parsed.tzinfo:
                    reset_at = parsed.astimezone(timezone.utc)
            except (ValueError, TypeError, OverflowError):
                pass
    return limit, remaining, reset_at


def record_headers(state, provider, headers):
    provider = str(provider).casefold()
    if provider not in PROVIDERS or not hasattr(state, "query_connection"):
        return
    parsed = parse_headers(headers)
    if not parsed:
        return
    limit, remaining, reset_at = parsed
    # DigiKey's reset value is a duration in seconds, unlike some other providers.
    if reset_at is None and provider == "digikey":
        values = {str(k).casefold(): str(v) for k, v in headers.items()}
        try:
            seconds = int(values["x-ratelimit-reset"])
            if 0 <= seconds <= 604800:
                reset_at = datetime.now(timezone.utc) + timedelta(seconds=seconds)
        except (KeyError, ValueError, OverflowError):
            pass
    try:
        with state.query_connection() as conn:
            conn.execute("""INSERT INTO cadivor_supplier_headers (provider, quota_limit, remaining, reset_at)
                VALUES (%s,%s,%s,%s) ON CONFLICT (provider) DO UPDATE SET
                quota_limit=EXCLUDED.quota_limit, remaining=EXCLUDED.remaining, reset_at=EXCLUDED.reset_at,
                observed_at=clock_timestamp()""", (provider, limit, remaining, reset_at))
    except Exception:  # noqa: BLE001
        LOG.warning("Supplier quota header telemetry write failed", exc_info=True)


def snapshot(state):
    if not hasattr(state, "query_connection"):
        raise RuntimeError("Shared supplier health requires Postgres.")
    with state.query_connection() as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        today = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        rows = conn.execute("""SELECT provider,
            coalesce(sum(requests) FILTER (WHERE bucket >= %s),0), coalesce(sum(requests),0),
            coalesce(sum(hits),0), coalesce(sum(misses),0),
            coalesce(sum(rate_limits),0), coalesce(sum(deferred),0)
            FROM cadivor_supplier_usage
            WHERE bucket >= date_trunc('minute', %s::timestamptz - interval '24 hours')
            GROUP BY provider""", (today, now)).fetchall()
        usage = {r[0]: tuple(int(v) for v in r[1:]) for r in rows}
        caps = dict(conn.execute("SELECT provider, daily_cap FROM cadivor_supplier_limits").fetchall())
        headers = {r[0]: r[1:] for r in conn.execute(
            "SELECT provider, quota_limit, remaining, reset_at, observed_at FROM cadivor_supplier_headers").fetchall()}
        budgets = {r[0]: r[1:] for r in conn.execute("""SELECT provider, admitted FROM cadivor_supplier_capacity
            WHERE day = (clock_timestamp() AT TIME ZONE 'UTC')::date""").fetchall()}
        pacing = {r[0]: r[1:] for r in conn.execute("""SELECT provider, next_at, local_until, provider_until
            FROM cadivor_supplier_pacing""").fetchall()}
    result = []
    for provider in PROVIDERS:
        today_requests, requests, hits, misses, limited, deferred = usage.get(provider, (0, 0, 0, 0, 0, 0))
        next_at, local_until, provider_until = pacing.get(provider, (None, None, None))
        # Legacy rows lack provenance. Preserve their longer waits as protected.
        protected = max((v for v in (
            provider_until if provider_until and provider_until > now else None,
            next_at if next_at and next_at > now + timedelta(seconds=2) else None,
        ) if v), default=None)
        local = local_until if local_until and local_until > now else None
        retry = max((v for v in (protected, local) if v), default=None)
        h = headers.get(provider)
        quota = None
        if h:
            limit, remaining, reset, observed = h
            quota = {"limit": int(limit), "remaining": int(remaining),
                     "reset_at": reset.isoformat() if reset else None, "observed_at": observed.isoformat(),
                     "stale": bool((reset and reset <= now) or observed < now - timedelta(hours=24))}
        from integrations.supplier_capacity import daily_budget, interactive_limit
        budget = daily_budget(provider, caps.get(provider))
        result.append({"provider": provider, "daily_cap": int(caps[provider]) if provider in caps else None,
                       "budget_daily": budget, "budget_interactive": interactive_limit(budget),
                       "budget_admitted": int(budgets.get(provider, (today_requests,))[0]),
                       "requests_today": today_requests, "requests_24h": requests, "cache_hits": hits, "cache_misses": misses,
                       "http_429s": limited, "deferred_calls": deferred,
                       "retry_at": retry.isoformat() if retry else None,
                       "protected_until": protected.isoformat() if protected else None,
                       "local_until": local.isoformat() if local else None, "quota": quota})
    return {"as_of": now.isoformat(), "day_start_utc": today.isoformat(), "providers": result}


def update_cap(state, provider, cap, actor):
    import json
    if provider not in PROVIDERS or (cap is not None and (type(cap) is not int or not 1 <= cap <= 9_000_000_000_000_000)):
        raise ValueError("Enter a positive whole-number daily cap or clear the cap.")
    if not hasattr(state, "query_connection"):
        raise RuntimeError("Shared supplier health requires Postgres.")
    with state.query_connection() as conn, conn.transaction():
        if cap is None:
            conn.execute("DELETE FROM cadivor_supplier_limits WHERE provider=%s", (provider,))
        else:
            conn.execute("""INSERT INTO cadivor_supplier_limits (provider,daily_cap,updated_by)
                VALUES (%s,%s,%s) ON CONFLICT (provider) DO UPDATE SET daily_cap=EXCLUDED.daily_cap,
                updated_by=EXCLUDED.updated_by, updated_at=clock_timestamp()""", (provider, cap, actor))
        conn.execute("""INSERT INTO cadivor_supplier_admin_audit (provider,action,actor,details)
            VALUES (%s,'update_cap',%s,%s::jsonb)""", (provider, actor, json.dumps({"daily_cap": cap})))


def clear_local_cooldown(state, provider, actor):
    import json
    if provider not in PROVIDERS:
        raise ValueError("Unknown supplier.")
    if not hasattr(state, "query_connection"):
        raise RuntimeError("Shared supplier health requires Postgres.")
    with state.query_connection() as conn, conn.transaction():
        row = conn.execute("""UPDATE cadivor_supplier_pacing SET local_until=NULL
            WHERE provider=%s AND local_until > clock_timestamp() RETURNING provider""", (provider,)).fetchone()
        conn.execute("""INSERT INTO cadivor_supplier_admin_audit (provider,action,actor,details)
            VALUES (%s,'clear_local_cooldown',%s,%s::jsonb)""",
            (provider, actor, json.dumps({"cleared": bool(row)})))
    return bool(row)
