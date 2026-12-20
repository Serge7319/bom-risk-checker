import os
from contextlib import nullcontext

import pytest

from apps.api.postgres_store import PostgresWorkspaceStore


@pytest.mark.skipif(not os.environ.get("CADIVOR_TEST_POSTGRES_URL"), reason="PostgreSQL test service required")
def test_home_snapshot_matches_workspace_scoped_reads():
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    with psycopg.connect(os.environ["CADIVOR_TEST_POSTGRES_URL"], row_factory=dict_row) as conn:
        conn.execute("CREATE TEMP TABLE migration_projects (id text, workspace_id text, name text)")
        conn.execute("CREATE TEMP TABLE migration_boms (id text, workspace_id text, project_id text, latest_analysis_id text)")
        conn.execute("""CREATE TEMP TABLE migration_analyses (
            id text, workspace_id text, project_id text, bom_id text, revision_id text,
            project_name text, bom_name text, revision text, filename text, created_at timestamptz,
            updated_at timestamptz, health_score double precision, health_status text,
            high_risk_count int, medium_risk_count int, low_risk_count int, total_parts int,
            mode text, has_hierarchy boolean, top_rolled_risk text)""")
        conn.execute("CREATE TEMP TABLE migration_reports (id text, workspace_id text, payload jsonb)")
        conn.execute("INSERT INTO migration_projects VALUES ('p1','w1','Project'), ('p2','w2','Other')")
        conn.execute("INSERT INTO migration_boms VALUES ('b1','w1','p1','a1'), ('b2','w2','p2','a2')")
        conn.execute("""INSERT INTO migration_analyses (id, workspace_id, project_id, bom_id, filename, created_at)
            VALUES ('a1','w1','p1','b1','bom.csv',NOW()), ('a2','w2','p2','b2','other.csv',NOW())""")
        conn.execute("INSERT INTO migration_reports VALUES (%s,%s,%s), (%s,%s,%s)",
                     ('a1','w1',Jsonb({'parts': [{'mpn': 'A'}]}), 'a2','w2',Jsonb({'parts': [{'mpn': 'B'}]})))
        store = object.__new__(PostgresWorkspaceStore)
        store._home_snapshot_rows = lambda sql, params: conn.execute(sql, params).fetchall()
        reports, parts, projects = store.home_dashboard_snapshot(workspace_id="w1")
        assert [row["id"] for row in reports] == ["a1"]
        assert parts == [{"mpn": "A", "analysis_id": "a1", "workspace_id": "w1", "filename": "bom.csv"}]
        assert projects == [{"id": "p1", "boms": [{"id": "b1", "latest_analysis_id": "a1"}], "bom_count": 1}]
        store._home_snapshot_rows = lambda sql, params: conn.execute(sql, params).fetchall()
        overview = store.home_dashboard_overview(workspace_id="w1")
        assert (overview["saved_analyses"], overview["saved_boms"], overview["active_projects"]) == (1, 1, 1)
        assert overview["latest"]["id"] == "a1"
