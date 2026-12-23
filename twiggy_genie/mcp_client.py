from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


@asynccontextmanager
async def connect_mcp(url: str, token: str) -> AsyncIterator[ClientSession]:
    target = urlsplit(url)
    if (
        target.scheme != "http"
        or target.hostname != "127.0.0.1"
        or target.username is not None
        or target.path != "/mcp"
        or target.query
        or target.fragment
    ):
        raise ValueError("Set the internal MCP URL to http://127.0.0.1:<port>/mcp.")
    async with (
        httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            trust_env=False,
            timeout=20,
        ) as http,
        streamable_http_client(url, http_client=http) as streams,
        ClientSession(*streams) as session,
    ):
        await session.initialize()
        yield session
