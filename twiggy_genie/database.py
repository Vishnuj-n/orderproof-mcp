from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg_pool import ConnectionPool, PoolClosed, PoolTimeout


class DatabaseUnavailable(Exception):
    pass


class Database:
    def __init__(self, url: str, *, max_size: int = 8) -> None:
        self._url = url
        self._pool = ConnectionPool(
            conninfo=url,
            min_size=0,
            max_size=max_size,
            timeout=5,
            open=True,
            kwargs={"connect_timeout": 5, "prepare_threshold": None},
            check=ConnectionPool.check_connection,
        )

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Connection]:
        try:
            with self._pool.connection() as connection, connection.transaction():
                yield connection
        except (psycopg.Error, PoolTimeout, PoolClosed):
            raise DatabaseUnavailable("Commerce storage is unavailable.") from None

    def close(self) -> None:
        self._pool.close()
