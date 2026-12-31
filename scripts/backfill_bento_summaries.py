"""Paced, resumable backfill of missing or outdated Bento summaries.

Run from the repository root with CADIVOR_MIGRATION_DATABASE_URL configured.
Each analysis is committed independently. No supplier requests are made.
"""
from __future__ import annotations

import argparse
import time

from apps.api.bento_summary import VERSION
from apps.api.postgres_store import PostgresWorkspaceStore, close_workspace_pools


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.limit <= 10000 or args.delay < 0.1:
        parser.error("Use a limit of 1–10000 and a delay of at least 0.1 seconds.")
    store = PostgresWorkspaceStore()
    try:
        if args.dry_run:
            with store._connect() as conn:
                row = conn.execute(
                    "SELECT count(*) AS n FROM migration_analyses a "
                    "JOIN migration_reports r ON r.id=a.id AND r.workspace_id=a.workspace_id "
                    "WHERE a.bento_summary->'bento_summary'->>'version' IS DISTINCT FROM %s",
                    (str(VERSION),),
                ).fetchone()
            print(f"Pending summaries: {row['n']}")
            return
        completed = 0
        for _ in range(args.limit):
            with store._connect() as conn:
                row = conn.execute(
                    "SELECT a.id, a.workspace_id FROM migration_analyses a "
                    "JOIN migration_reports r ON r.id=a.id AND r.workspace_id=a.workspace_id "
                    "WHERE a.bento_summary->'bento_summary'->>'version' IS DISTINCT FROM %s "
                    "ORDER BY a.created_at, a.id LIMIT 1 FOR UPDATE OF a SKIP LOCKED",
                    (str(VERSION),),
                ).fetchone()
                if not row:
                    break
                if store._refresh_bento_summary(conn, row["id"], row["workspace_id"]) is None:
                    raise RuntimeError("Saved report disappeared during backfill")
            completed += 1
            time.sleep(args.delay)
        print(f"Summaries updated: {completed}")
    finally:
        close_workspace_pools()


if __name__ == "__main__":
    main()
