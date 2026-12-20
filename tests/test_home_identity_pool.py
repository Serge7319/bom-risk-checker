from unittest.mock import MagicMock, Mock, patch

import pytest

from apps.api import postgres_store
from apps.api.sandbox_auth import _PostgresAuthStore


@pytest.mark.parametrize("pool_available", [True, False])
def test_home_identity_uses_pool_or_same_direct_query(pool_available):
    pool_module = pytest.importorskip("psycopg_pool")
    store = _PostgresAuthStore("test")
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {
        "revoked": True, "membership": None, "account": None,
    }
    direct = MagicMock()
    direct.__enter__.return_value = conn
    pooled = MagicMock()
    pooled.connection.return_value.__enter__.return_value = conn
    if not pool_available:
        pooled.connection.side_effect = pool_module.PoolTimeout("busy")
    with patch.object(store, "ensure_schema"), patch.object(store, "_connect", return_value=direct) as connect, \
         patch.object(postgres_store, "_home_read_pool", return_value=pooled):
        result = store.auth_identity_snapshot("uid", " USER@EXAMPLE.COM ", "hash", pooled=True)
    assert result["revoked"] is True
    assert conn.execute.call_args.args[1] == ("hash", "uid", "user@example.com")
    assert connect.called is not pool_available
