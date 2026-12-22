import asyncio
import socket
import threading
import time
from collections.abc import Iterator

import httpx
import httpx2
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

PROFILE = {"diet": "veg", "allergens": ["peanut"], "city": "Pune", "budget": 500}


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    from twiggy_genie.app import app

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started, "Local FastAPI server did not start"
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive(), "Local FastAPI server did not stop"


def issue_token(client: httpx.Client) -> str:
    response = client.post("/api/eval/token", json=PROFILE)
    response.raise_for_status()
    payload = response.json()
    assert list(payload) == ["token"]
    token = payload["token"]
    assert isinstance(token, str) and token
    return token


def test_eval_issues_fresh_credentials_for_identical_profiles(base_url: str) -> None:
    with httpx.Client(base_url=base_url) as client:
        assert issue_token(client) != issue_token(client)


@pytest.mark.parametrize("authorization", [None, "Bearer unknown-token", "Basic dGVzdA=="])
def test_mcp_requires_a_valid_bearer(base_url: str, authorization: str | None) -> None:
    headers = {"Accept": "application/json, text/event-stream"}
    if authorization is not None:
        headers["Authorization"] = authorization

    response = httpx.post(f"{base_url}/mcp", headers=headers, json={})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Bearer")


def test_mcp_client_discovers_typed_pune_menu(base_url: str) -> None:
    with httpx.Client(base_url=base_url) as http:
        token = issue_token(http)

    async def read_menu() -> None:
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            httpx2.AsyncClient(headers=headers) as http,
            streamable_http_client(f"{base_url}/mcp", http_client=http) as streams,
            ClientSession(*streams, read_timeout_seconds=5) as client,
        ):
            await client.initialize()
            tools = await client.list_tools()
            menu_tool = next(tool for tool in tools.tools if tool.name == "get_menu")
            assert menu_tool.input_schema["required"] == ["restaurant_id"]
            assert menu_tool.input_schema["properties"]["restaurant_id"]["type"] == "string"
            assert menu_tool.output_schema is not None
            assert menu_tool.output_schema["properties"]["dishes"]["type"] == "array"

            result = await client.call_tool("get_menu", {"restaurant_id": "R023"})
            assert not result.is_error
            menu = result.structured_content
            assert menu is not None
            assert menu["restaurant"]["id"] == "R023"
            assert menu["restaurant"]["city"] == "Pune"
            assert "description" not in menu["restaurant"]
            dishes = {dish["id"]: dish for dish in menu["dishes"]}
            assert dishes["D0558"]["name"] == "Peanut Chikki (Large)"
            assert dishes["D0558"]["allergens"] == ["peanut"]
            assert dishes["D0562"]["name"] == "Fruit Custard (Special)"
            assert dishes["D0562"]["price"] == 100
            assert "221B Baker Street" not in result.model_dump_json()

    asyncio.run(read_menu())
