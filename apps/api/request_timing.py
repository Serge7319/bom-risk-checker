"""Per-request timing of worker waits, authentication and database checkout."""
from __future__ import annotations

from contextvars import ContextVar
import logging
import time

TIMINGS: ContextVar[dict[str, float] | None] = ContextVar("request_timings", default=None)
LOG = logging.getLogger(__name__)


def count_query() -> None:
    values = TIMINGS.get()
    if values is not None:
        values["db_queries"] = values.get("db_queries", 0) + 1


def add(name: str, seconds: float) -> None:
    values = TIMINGS.get()
    if values is not None:
        values[name] = values.get(name, 0) + seconds * 1000


class RequestTimingMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        timings: dict[str, float] = {"db_queries": 0, "db_sql": 0.0}
        token = TIMINGS.set(timings)
        started = time.perf_counter()

        async def timed_send(message):
            if message["type"] == "http.response.start":
                timings["app"] = (time.perf_counter() - started) * 1000
                headers = list(message.get("headers", []))
                length = next((v for k, v in headers if k.lower() == b"content-length"), None)
                if length is not None:
                    timings["payload_kb"] = int(length) / 1024
                # Durations can overlap. Counts and sizes use descriptions because
                # Server-Timing's dur field is reserved for elapsed milliseconds.
                metrics = []
                for key, value in timings.items():
                    if key == "db_queries":
                        metrics.append(f'db_queries;desc="{int(value)}"')
                    elif key == "payload_kb":
                        metrics.append(f'payload_kb;desc="{value:.1f}"')
                    else:
                        metrics.append(f"{key};dur={value:.1f}")
                if "auth" in timings:
                    metrics.append(f'auth_ms;dur={timings["auth"]:.1f}')
                if "db_sql" in timings:
                    metrics.append(f'db_query_ms;dur={timings["db_sql"]:.1f}')
                metrics.append(f'compute_ms;dur={timings.get("compute", 0):.1f}')
                header = ", ".join(metrics)
                headers.append((b"server-timing", header.encode("ascii")))
                message = {**message, "headers": headers}
                if timings["app"] >= 1000:
                    # Log the route template when available, avoiding IDs and query strings.
                    route = scope.get("route")
                    endpoint = scope.get("endpoint")
                    route_name = getattr(route, "path", None) or getattr(endpoint, "__name__", "unresolved")
                    LOG.warning("slow_request method=%s route=%s timings_ms=%s",
                                scope.get("method"), route_name,
                                {key: round(value, 1) for key, value in timings.items()})
            await send(message)
        try:
            await self.app(scope, receive, timed_send)
        finally:
            TIMINGS.reset(token)
