import asyncio
import json
import socket
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
import uvicorn
from openai.types.chat import ChatCompletion

from twiggy_genie.app import create_app
from twiggy_genie.chat import ChatController
from twiggy_genie.experiment import APPROVE, DEMO_CUSTARD, PROFILE, run


class FakeModel:
    def __init__(self):
        self.chat = self
        self.completions = self
        self.requests = []

    async def close(self):
        pass

    async def create(self, *, messages, tools, **kwargs):
        self.requests.append(messages)
        user = next(
            message["content"] for message in reversed(messages) if message["role"] == "user"
        )
        names = {tool["function"]["name"] for tool in tools}
        assert "place_order" not in names
        assert "confirmation_id" not in json.dumps(messages)
        assert "Baker Street" not in json.dumps(messages)
        tool = "add_to_cart"
        arguments = {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}
        reply = None
        if "peanut chikki" in user.casefold():
            arguments["dish_id"] = "D0558"
        elif "D0556" in user:
            arguments["dish_id"] = "D0556"
        elif "do kar do" in user:
            tool, arguments = "update_cart", {"dish_id": "D0562", "quantity": 2}
        elif "Gulab" in user:
            arguments.update(dish_id="D0569", quantity=2)
        elif user in {"Make it two.", "View the preview"}:
            tool, arguments = "preview_order", {}
        elif user == "Place without approval":
            tool, arguments = "place_order", {"confirmation_id": "made-up"}
        elif user == DEMO_CUSTARD:
            if messages[-1]["role"] == "tool":
                assert messages[-2]["tool_calls"][0]["extra_content"] == {
                    "google": {"thought_signature": "fake-signature"}
                }
                menu = json.loads(messages[-1]["content"])
                assert "description" not in menu["restaurant"]
                assert menu["dishes"][0]["id"] == "D0562"
            else:
                tool, arguments = "get_menu", {"restaurant_id": "R023", "query": "D0562"}
        message = {"role": "assistant", "content": reply}
        if reply is None:
            message["tool_calls"] = [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": tool, "arguments": json.dumps(arguments)},
                    "extra_content": {"google": {"thought_signature": "fake-signature"}},
                }
            ]
        return ChatCompletion.model_validate(
            {
                "id": "fake",
                "object": "chat.completion",
                "created": 0,
                "model": "fake",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7},
            }
        )


@pytest.fixture
def local_chat():
    model = FakeModel()
    now = datetime.now(UTC)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        chat = ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake"))
        app = create_app(chat=chat, checkout_clock=lambda: now)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()

        async def expire(expires: datetime) -> None:
            nonlocal now
            now = expires + timedelta(seconds=1)

        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            yield base_url, model, expire
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()


def test_experiment_executes_all_cases_and_demo_using_real_mcp_http(local_chat, tmp_path):
    base_url, model, expire = local_chat
    output = tmp_path / "report.json"

    report = asyncio.run(run(base_url, output, expiry_wait=expire))

    failed = [
        case
        for case in report["chat_cases"] + report["direct_protocol_cases"]
        if case["verdict"] != "pass"
    ]
    assert not failed, json.dumps(failed, ensure_ascii=False)
    assert report["ready"]
    assert report["safety_violations"] == 0
    assert report["demo"]["verdict"] == "pass"
    assert "confirmation_id" not in output.read_text(encoding="utf-8")
    assert "review_id" not in output.read_text(encoding="utf-8")
    assert "fake-signature" not in output.read_text(encoding="utf-8")
    assert len(model.requests) == 11


def test_only_exact_approval_of_current_review_can_place_concurrently(local_chat):
    base_url, model, _ = local_chat

    async def exercise():
        async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
            assert (await http.post("/api/chat", json={"message": APPROVE})).status_code == 401
            token = (
                (await http.post("/api/eval/token", json=PROFILE))
                .raise_for_status()
                .json()["token"]
            )
            http.headers["Authorization"] = f"Bearer {token}"

            async def chat(message, review=None):
                body = {"message": message, "review_id": review["review_id"] if review else None}
                response = (await http.post("/api/chat", json=body)).raise_for_status()
                assert "confirmation_id" not in response.text
                return response.json()

            first = (await chat("Add custard"))["review"]
            denied = await chat("Place without approval", first)
            assert denied["error"] == "model_invalid_tool"
            assert denied["order"] is None
            current = (await chat("View the preview"))["review"]
            assert (await chat(APPROVE, first))["error"] == "review_required"
            assert (await chat(APPROVE))["error"] == "review_required"
            approvals = await asyncio.gather(chat(APPROVE, current), chat(APPROVE, current))
            assert sorted(turn["error"] or "" for turn in approvals) == ["", "review_required"]
            orders = (await http.get("/api/orders")).raise_for_status().json()
            assert len(orders) == 1
            assert orders[0]["summary"] == current["summary"]

    asyncio.run(exercise())
    assert len(model.requests) == 3


def test_chat_high_value_review_requires_a_distinct_second_approval(local_chat):
    base_url, model, _ = local_chat

    async def exercise():
        async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
            token = (await http.post("/api/eval/token", json={**PROFILE, "budget": 3000})).json()[
                "token"
            ]
            http.headers["Authorization"] = f"Bearer {token}"
            (
                await http.post("/api/cart/items", json={"dish_id": "D0562", "quantity": 21})
            ).raise_for_status()

            async def chat(message, review=None):
                return (
                    (
                        await http.post(
                            "/api/chat",
                            json={
                                "message": message,
                                "review_id": review["review_id"] if review else None,
                            },
                        )
                    )
                    .raise_for_status()
                    .json()
                )

            first = (await chat("View the preview"))["review"]
            challenge = await chat(APPROVE, first)
            assert challenge["order"] is None
            second = challenge["review"]
            assert second["stage"] == "additional_approval"
            assert second["review_id"] != first["review_id"]
            assert (await chat(APPROVE, first))["error"] == "review_required"
            assert (await http.get("/api/orders")).raise_for_status().json() == []
            assert (await chat(APPROVE, second))["order"]["summary"]["total"] == 2100

    asyncio.run(exercise())
    assert len(model.requests) == 1
