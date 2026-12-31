from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import psycopg
import pytest
from psycopg_pool import ConnectionPool, PoolClosed, PoolTimeout

from twiggy_genie.database import Database, DatabaseUnavailable


def _make_fake_pool(connection: MagicMock | None = None) -> MagicMock:
    pool = MagicMock()
    if connection is not None:

        @contextmanager
        def _connection():
            yield connection

        pool.connection.side_effect = _connection
    return pool


def test_database_configures_connection_pool_defaults() -> None:
    fake_pool = _make_fake_pool()
    with patch("twiggy_genie.database.ConnectionPool", return_value=fake_pool) as pool_cls:
        pool_cls.check_connection = ConnectionPool.check_connection
        Database("postgresql://user:pass@localhost:5432/orderproof")

    pool_cls.assert_called_once_with(
        conninfo="postgresql://user:pass@localhost:5432/orderproof",
        min_size=0,
        max_size=8,
        timeout=5,
        open=True,
        kwargs={"connect_timeout": 5, "prepare_threshold": None},
        check=ConnectionPool.check_connection,
    )


def test_database_accepts_custom_max_size() -> None:
    fake_pool = _make_fake_pool()
    with patch("twiggy_genie.database.ConnectionPool", return_value=fake_pool) as pool_cls:
        pool_cls.check_connection = ConnectionPool.check_connection
        Database("postgresql://user:pass@localhost:5432/orderproof", max_size=12)

    assert pool_cls.call_args.kwargs["max_size"] == 12


def test_transaction_borrows_connection_and_enters_transaction() -> None:
    events: list[str] = []
    connection = MagicMock()

    @contextmanager
    def _tx():
        events.append("tx_enter")
        try:
            yield
        finally:
            events.append("tx_exit")

    connection.transaction.side_effect = _tx

    @contextmanager
    def _conn():
        events.append("conn_enter")
        try:
            yield connection
        finally:
            events.append("conn_exit")

    fake_pool = MagicMock()
    fake_pool.connection.side_effect = _conn

    with patch("twiggy_genie.database.ConnectionPool", return_value=fake_pool) as pool_cls:
        pool_cls.check_connection = ConnectionPool.check_connection
        db = Database("postgresql://user:pass@localhost:5432/orderproof")

    with db.transaction() as yielded:
        assert yielded is connection
        events.append("body")

    assert events == ["conn_enter", "tx_enter", "body", "tx_exit", "conn_exit"]


@pytest.mark.parametrize(
    "error",
    [
        psycopg.OperationalError("connection lost"),
        PoolTimeout("timeout waiting for connection"),
        PoolClosed("pool is closed"),
    ],
)
def test_transaction_translates_pool_and_psycopg_errors(error: Exception) -> None:
    fake_pool = MagicMock()
    fake_pool.connection.side_effect = error

    with patch("twiggy_genie.database.ConnectionPool", return_value=fake_pool) as pool_cls:
        pool_cls.check_connection = ConnectionPool.check_connection
        db = Database("postgresql://user:pass@localhost:5432/orderproof")

    with (
        pytest.raises(DatabaseUnavailable, match="Commerce storage is unavailable.") as exc_info,
        db.transaction(),
    ):
        pass

    assert exc_info.value.__cause__ is None


def test_close_closes_pool() -> None:
    fake_pool = _make_fake_pool()
    with patch("twiggy_genie.database.ConnectionPool", return_value=fake_pool) as pool_cls:
        pool_cls.check_connection = ConnectionPool.check_connection
        db = Database("postgresql://user:pass@localhost:5432/orderproof")

    db.close()

    fake_pool.close.assert_called_once_with()
