import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
from fastapi import FastAPI
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from openai.types.chat import ChatCompletion

DEFAULT_CATALOG_DIR = Path(__file__).resolve().parents[1] / "data" / "twiggy_genie_v1"
HAS_LOCAL_CATALOG = all(
    (DEFAULT_CATALOG_DIR / name).is_file()
    for name in ("restaurants.json", "dishes.json", "intents.json")
)
requires_catalog = pytest.mark.skipif(
    not HAS_LOCAL_CATALOG,
    reason="Local organizer catalog (data/twiggy_genie_v1) is not present",
)


@contextmanager
def run_server(app_or_factory: Any) -> Iterator[str]:
    """Run an ASGI app in a background Uvicorn thread on an ephemeral port."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        app = app_or_factory if isinstance(app_or_factory, FastAPI) else app_or_factory(base_url)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started, "Local FastAPI server did not start"
            yield base_url
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive(), "Local FastAPI server did not stop"


def patch_in_memory_mcp(monkeypatch: Any, app: Any) -> None:
    """Route twiggy_genie.chat.connect_mcp directly to an ASGI app without a socket."""

    @asynccontextmanager
    async def local_mcp(url: str, token: str):
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app),
                headers={"Authorization": f"Bearer {token}"},
            ) as http,
            streamable_http_client(url, http_client=http) as streams,
            ClientSession(*streams) as session,
        ):
            await session.initialize()
            yield session

    monkeypatch.setattr("twiggy_genie.chat.connect_mcp", local_mcp)


def tool_call_completion(
    name: str,
    arguments: dict[str, Any] | str = "{}",
    *,
    call_id: str = "call_1",
    extra_content: dict[str, Any] | None = None,
) -> ChatCompletion:
    """Build a ChatCompletion containing a single function tool call."""
    args_json = arguments if isinstance(arguments, str) else json.dumps(arguments)
    tool_call: dict[str, Any] = {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": args_json},
    }
    if extra_content is not None:
        tool_call["extra_content"] = extra_content
    return calls_completion([tool_call])


def calls_completion(tool_calls: list[dict[str, Any]]) -> ChatCompletion:
    """Build a ChatCompletion containing arbitrary raw tool_calls."""
    return ChatCompletion.model_validate(
        {
            "id": "fake",
            "object": "chat.completion",
            "created": 0,
            "model": "fake",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "content": None, "tool_calls": tool_calls},
                }
            ],
            "usage": {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7},
        }
    )


def text_completion(content: str, *, include_usage: bool = True) -> ChatCompletion:
    """Build a final assistant text ChatCompletion."""
    payload: dict[str, Any] = {
        "id": "fake",
        "object": "chat.completion",
        "created": 0,
        "model": "fake",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
    }
    if include_usage:
        payload["usage"] = {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7}
    return ChatCompletion.model_validate(payload)


class ScriptedModel:
    """Deterministic fake OpenAI client returning a pre-scripted queue of responses."""

    def __init__(
        self,
        responses: list[ChatCompletion] | None = None,
        *,
        on_request: Callable[[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]], None]
        | None = None,
    ) -> None:
        self.chat = self
        self.completions = self
        self._responses = list(responses or [])
        self._on_request = on_request
        self.requests: list[list[dict[str, Any]]] = []
        self.kwargs: list[dict[str, Any]] = []

    async def close(self) -> None:
        pass

    async def create(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        **kwargs: Any,
    ) -> ChatCompletion:
        self.requests.append(list(messages))
        self.kwargs.append(kwargs)
        if self._on_request is not None:
            self._on_request(messages, tools, kwargs)
        assert self._responses, f"ScriptedModel ran out of responses on request #{len(self.requests)}"
        return self._responses.pop(0)
