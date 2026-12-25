from collections.abc import Iterator
from contextlib import contextmanager

import psycopg


class DatabaseUnavailable(Exception):
    pass


class Database:
    def __init__(self, url: str) -> None:
        self._url = url

    @contextmanager
    def transaction(self) -> Iterator[psycopg.Connection]:
        try:
            with psycopg.connect(self._url, connect_timeout=5, prepare_threshold=None) as connection:
                yield connection
        except psycopg.Error:
            raise DatabaseUnavailable("Commerce storage is unavailable.") from None
