from apps.api import postgres_store


def test_home_pool_warms_once_and_closes(monkeypatch):
    import psycopg_pool

    created = []

    class Pool:
        def __init__(self, url, **options):
            self.url, self.options, self.closed = url, options, False
            created.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setattr(postgres_store, "_HOME_POOLS", {})
    monkeypatch.setattr(psycopg_pool, "ConnectionPool", Pool)
    postgres_store.warm_home_read_pool("test-db")
    postgres_store.warm_home_read_pool("test-db")
    assert len(created) == 1
    assert created[0].options["min_size"] == 2
    assert created[0].options["kwargs"]["autocommit"] is True
    postgres_store.close_home_read_pools()
    assert created[0].closed
