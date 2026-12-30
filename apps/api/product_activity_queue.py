"""Bounded, best-effort product analytics writer. Audit and billing events stay synchronous."""
from __future__ import annotations

import logging
import hashlib
import queue
import threading
import time
from typing import Any

from apps.api import admin_intelligence

LOG = logging.getLogger(__name__)
MAX_BATCH = 50
_queue: queue.Queue = queue.Queue(maxsize=2000)
_stop = threading.Event()
_thread: threading.Thread | None = None
_lock = threading.Lock()
_dropped = 0
_auth_slots = threading.BoundedSemaphore(2)
_recent: dict[str, float] = {}
_inflight: set[str] = set()


def begin_auth(authorization: str) -> str | None:
    """Bound optional analytics authentication. Dropped batches are never stored."""
    key = hashlib.sha256(authorization.encode()).hexdigest()
    now = time.monotonic()
    with _lock:
        if key in _inflight or now - _recent.get(key, float('-inf')) < 30:
            return None
        if not _auth_slots.acquire(blocking=False):
            return None
        _inflight.add(key)
    return key


def end_auth(key: str, *, accepted: bool) -> None:
    with _lock:
        _inflight.discard(key)
        if accepted:
            _recent[key] = time.monotonic()
            if len(_recent) > 2048:
                _recent.pop(next(iter(_recent)))
        _auth_slots.release()


def validate_event(body: dict[str, Any]) -> tuple[str, str, str, int]:
    import re
    event = str(body.get("event") or "")
    page = str(body.get("page") or "")
    session = str(body.get("session_id") or "")
    if event not in admin_intelligence.CLIENT_EVENTS or not re.fullmatch(r"/[A-Za-z0-9/_-]{0,159}", page):
        raise ValueError("Invalid activity event.")
    if not re.fullmatch(r"[a-f0-9-]{36}", session):
        raise ValueError("Invalid activity session.")
    try:
        duration = int(body.get("duration_ms") or 0) if event == "page_duration" else 0
    except (ValueError, TypeError):
        raise ValueError("Invalid activity duration.") from None
    return event, admin_intelligence.safe_page(page), session, max(0, min(duration, 1800000))


def enqueue(ctx: dict[str, Any], bodies: list[dict]) -> int:
    """Validate the whole batch before accepting any of it. Drop on overload."""
    global _dropped
    events = [(str(ctx["user_id"]), str(ctx.get("workspace_id") or ""), *validate_event(body))
              for body in bodies]
    accepted = 0
    for event in events:
        try:
            _queue.put_nowait(event)
            accepted += 1
        except queue.Full:
            with _lock:
                _dropped += 1
    return accepted


def _write(batch: list[tuple]) -> None:
    with admin_intelligence._connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '5s'")
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO migration_user_product_events "
                "(user_id,workspace_id,event_type,page,session_id,duration_ms,metadata) "
                "VALUES (%s,%s,%s,%s,%s,%s,'{}'::jsonb)", batch,
            )


def _run() -> None:
    global _dropped
    while not _stop.is_set() or not _queue.empty():
        try:
            first = _queue.get(timeout=0.5)
        except queue.Empty:
            continue
        batch = [first]
        while len(batch) < MAX_BATCH:
            try:
                batch.append(_queue.get_nowait())
            except queue.Empty:
                break
        try:
            _write(batch)
        except Exception:
            with _lock:
                _dropped += len(batch)
            LOG.warning("product_activity_batch_dropped", exc_info=True)
            # Avoid repeatedly connecting to an unavailable database.
            _stop.wait(1)
        finally:
            for _ in batch:
                _queue.task_done()
        with _lock:
            dropped, _dropped = _dropped, 0
        if dropped:
            LOG.warning("product_activity_events_dropped count=%s", dropped)


def start() -> None:
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _stop.clear()
        _thread = threading.Thread(target=_run, name="product-activity", daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()
    if _thread:
        _thread.join(timeout=6)
