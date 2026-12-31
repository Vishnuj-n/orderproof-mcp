from collections.abc import Iterator
from functools import wraps
from os import environ
from typing import Any

import httpx
import httpx2
import pytest

_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _with_loopback_no_proxy(existing: str | None) -> str:
    entries = [part.strip() for part in (existing or "").split(",") if part.strip()]
    for host in _LOOPBACK_HOSTS:
        if host not in entries:
            entries.append(host)
    return ",".join(entries)


def _wrap_init_trust_env(cls: type[Any], default_verify: Any = None) -> Any:
    original_init = cls.__init__

    @wraps(original_init)
    def wrapped_init(self: Any, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("trust_env", False)
        if default_verify is not None:
            kwargs.setdefault("verify", default_verify)
        original_init(self, *args, **kwargs)

    return wrapped_init


@pytest.fixture(scope="session", autouse=True)
def local_http_defaults() -> Iterator[None]:
    """Bypass environment proxies for loopback and default httpx clients to trust_env=False."""
    default_verify = httpx.create_ssl_context(trust_env=False)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CLOUDFLARE_ACCOUNT_ID", "")
        mp.setenv("CLOUDFLARE_API_TOKEN", "")
        for env_key in ("NO_PROXY", "no_proxy"):
            mp.setenv(env_key, _with_loopback_no_proxy(environ.get(env_key)))
        for client_cls in (httpx.Client, httpx.AsyncClient):
            mp.setattr(client_cls, "__init__", _wrap_init_trust_env(client_cls, default_verify))
        mp.setattr(httpx2.AsyncClient, "__init__", _wrap_init_trust_env(httpx2.AsyncClient))
        yield
