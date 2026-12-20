from contextlib import nullcontext

from starlette.testclient import TestClient

from apps.api import main


def test_home_dashboard_scores_only_displayed_reviews(monkeypatch):
    class Store:
        backend = "postgres"
        selected = None

        def read_session(self):
            return nullcontext()

        def list_reports(self, *, workspace_id):
            assert workspace_id == "workspace-a"
            return [{"id": str(i), "project_name": "Project", "bom_name": str(i)}
                    for i in range(30)]

        def analyses_and_parts(self, *, workspace_id, summary_rows, parts_only=False):
            assert workspace_id == "workspace-a"
            assert parts_only is True
            self.selected = [row["id"] for row in summary_rows]
            return summary_rows, []

        def home_project_index(self, *, workspace_id):
            assert workspace_id == "workspace-a"
            return [{"id": "project", "bom_count": 30}]

    store = Store()
    monkeypatch.setattr(main, "get_store", lambda: store)
    monkeypatch.setattr(main, "_auth_context", lambda request, **kwargs: ({"workspace_id": "workspace-a"}, None))
    response = TestClient(main.app).get("/workspace/home?view=dashboard")
    assert response.status_code == 200
    assert store.selected == [str(i) for i in range(12)]
    assert response.json()["metrics"]["saved_analyses"] == 30
    assert len(response.json()["recent_analyses"]) == 12
    assert "dashboard_data;dur=" in response.headers["server-timing"]
