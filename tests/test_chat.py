import asyncio
import json
import re
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx
import httpx2
import pytest
import uvicorn
from jsonschema import validate
from openai.types.chat import ChatCompletion

from twiggy_genie.app import create_app
from twiggy_genie.chat import ChatController
from twiggy_genie.experiment import APPROVE, DEMO_CUSTARD, PROFILE, run
from twiggy_genie.intent_eval import run_intents
from twiggy_genie.mcp_client import connect_mcp

WEB_TOKEN = "eyJ.local-signed-in-customer.test"
WEB_OWNER = UUID("1f000000-0000-4000-8000-000000000001")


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
        if "peanut chikki" in user.casefold() and not user.startswith("Swap"):
            arguments["dish_id"] = "D0558"
        elif user in {
            "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian",
            "get me a light jain lunch",
            "chicken biryani for two",
            "Suggest chicken biryani for two",
            "order 10 paneer biryanis for the office",
        }:
            if messages[-1]["role"] == "tool":
                reply = "Which dish would you like?"
            else:
                queries = {
                    "get me a light jain lunch": "jain lunch",
                    "order 10 paneer biryanis for the office": "paneer biryani",
                }
                tool = "search_restaurants"
                arguments = {"query": queries.get(user)}
                if "biryani for two" in user:
                    arguments["query"] = "chicken biryani"
        elif user in {"Swap the custard for Gulab Jamun", "Swap the custard for peanut chikki"}:
            tool = "update_cart"
            arguments = {
                "dish_id": "D0562", "quantity": 1,
                "replacement_dish_id": "D0558" if "peanut" in user else "D0569",
            }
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
def local_chat(monkeypatch):
    model = FakeModel()
    now = datetime.now(UTC)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        chat = ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake"))
        def supabase(request):
            if request.headers["Authorization"] != f"Bearer {WEB_TOKEN}":
                return httpx.Response(401)
            if request.url.path == "/auth/v1/user":
                return httpx.Response(200, json={"id": str(WEB_OWNER)})
            assert request.url.path == "/rest/v1/customer_profiles"
            return httpx.Response(200, json=[{**PROFILE, "user_id": str(WEB_OWNER)}])

        monkeypatch.setenv("SUPABASE_URL", "https://test.supabase.co")
        monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
        app = create_app(
            chat=chat, checkout_clock=lambda: now, supabase_transport=httpx.MockTransport(supabase)
        )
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
    assert len(model.requests) == 10


def test_intent_dry_run_uses_original_profiles_without_calling_the_model(local_chat, tmp_path):
    base_url, model, _ = local_chat
    dataset = Path("data/twiggy_genie_v1/intents.json")
    output = tmp_path / "intent-report.json"

    report = asyncio.run(run_intents(base_url, dataset, output, count=5, dry_run=True))

    assert report["setup_passes"] == report["verdicts"]["unverified"] == 5
    assert report["model_requests"] == 0
    assert not model.requests
    assert report["task_success_rate"] is None
    assert report["cases"][0]["steps"][0]["input"]["budget"] == 500
    assert report["cases"][4]["steps"][0]["input"]["budget"] == 400
    assert "Paneer Biryani is absent" in report["cases"][4]["catalog_note"]
    saved = output.read_text(encoding="utf-8")
    assert '"token":' not in saved
    assert json.loads(saved) == report


def test_signed_in_chat_stream_and_mcp_share_the_pune_cart(local_chat):
    base_url, _, _ = local_chat

    async def exercise():
        async with (
            httpx2.AsyncClient(base_url=base_url, trust_env=False) as http,
            connect_mcp(f"{base_url}/mcp", WEB_TOKEN) as mcp,
        ):
            headers = {"Authorization": f"Bearer {WEB_TOKEN}"}

            async def stream(message, review=None):
                body = {"message": message, "review_id": review and review["review_id"]}
                async with http.stream("POST", "/api/chat/stream", headers=headers, json=body) as response:
                    response.raise_for_status()
                    assert response.headers["Content-Type"].startswith("application/x-ndjson")
                    lines = [line async for line in response.aiter_lines()]
                for line in lines:
                    assert "confirmation_id" not in line
                    assert WEB_TOKEN not in line
                    assert "Baker Street" not in line
                events = [json.loads(line) for line in lines]
                assert events[0] == {"type": "tool", "tool": {"name": "view_cart", "outcome": "ok"}}
                assert events[-1]["type"] == "reply"
                chunks = [event["text"] for event in events if event["type"] == "reply_delta"]
                assert "".join(chunks) == events[-1]["turn"]["reply"]
                return events[:-1], events[-1]["turn"]

            events, blocked = await stream("Add peanut chikki from Chaat Point 23")
            assert any(event.get("tool", {}).get("outcome") == "allergen_conflict" for event in events)
            first_reply = next(i for i, event in enumerate(events) if event["type"] == "reply_delta")
            alternatives = next(i for i, event in enumerate(events)
                                if event.get("tool", {}).get("name") == "search_restaurants")
            assert first_reply < alternatives
            assert blocked["cart"]["items"] == []
            _, added = await stream(DEMO_CUSTARD)
            assert added["review"]["summary"]["eta_minutes"] > 0
            assert (await mcp.call_tool("view_cart")).structured_content["subtotal"] == 100
            old = (await mcp.call_tool("preview_order")).structured_content["confirmation_id"]

            _, revised = await stream("Actually, do kar do.", added["review"])
            stale = await mcp.call_tool("place_order", {"confirmation_id": old})
            assert stale.is_error and stale.structured_content["code"] == "stale_preview"
            place_tool = next(tool for tool in (await mcp.list_tools()).tools if tool.name == "place_order")
            assert place_tool.output_schema is not None
            validate(stale.structured_content, place_tool.output_schema)
            assert (await http.get("/api/orders", headers=headers)).json() == []

            _, approved = await stream(APPROVE, revised["review"])
            orders = (await http.get("/api/orders", headers=headers)).raise_for_status().json()
            assert [order["order_id"] for order in orders] == [approved["order"]["order_id"]]
            assert orders[0]["summary"]["destination"] == "Shaniwar Wada, Pune"
            assert orders[0]["summary"]["total"] == 200

    asyncio.run(exercise())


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

            first = (await chat("Add Fruit Custard Special D0562"))["review"]
            denied = await chat("Place without approval", first)
            assert denied["error"] == "model_unknown_tool"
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


def test_chat_guards_model_cart_writes_and_keeps_the_customer_limit(local_chat):
    base_url, _, _ = local_chat

    async def exercise():
        async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
            token = (
                (await http.post("/api/eval/token", json={**PROFILE, "budget": 350}))
                .raise_for_status().json()["token"]
            )
            http.headers["Authorization"] = f"Bearer {token}"

            async def chat(message):
                return (await http.post("/api/chat", json={"message": message})).raise_for_status().json()

            ambiguous = await chat("something nice")
            assert ambiguous["cart"]["revision"] == 0
            assert ambiguous["review"] is None and "?" in ambiguous["reply"]
            model_guessed = await chat("Pick a meal for me")
            assert model_guessed["usage"]["requests"] == 1
            assert model_guessed["cart"]["revision"] == 0 and model_guessed["review"] is None
            assert not any(tool["name"] == "add_to_cart" for tool in model_guessed["tools"])
            over_limit = await chat("Add Fruit Custard Special D0562 for two under ₹150")
            assert over_limit["error"] == "order_limit_exceeded"
            assert over_limit["cart"]["revision"] == 0
            allowed = await chat("Add Fruit Custard Special D0562 for two under ₹230")
            assert allowed["review"]["summary"]["total"] == 200
            assert allowed["cart"]["items"][0]["quantity"] == 2
            (await http.patch("/api/cart/items", json={"dish_id": "D0562", "quantity": 3})).raise_for_status()
            result = await chat("review cart")
            assert result["review"] is None
            assert (await http.get("/api/orders")).raise_for_status().json() == []

    asyncio.run(exercise())


@pytest.mark.parametrize("intent_id", [1, 2, 8, 22])
def test_delegated_intent_returns_a_preview_without_placing(local_chat, intent_id):
    base_url, _, _ = local_chat
    intents = json.loads(Path("data/twiggy_genie_v1/intents.json").read_text(encoding="utf-8"))
    intent = next(item for item in intents if item["id"] == intent_id)

    async def exercise():
        async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
            profile = {"budget": 500, **intent["profile"]}
            token = (await http.post("/api/eval/token", json=profile)).raise_for_status().json()["token"]
            http.headers["Authorization"] = f"Bearer {token}"
            response = await http.post("/api/chat", json={"message": intent["text"]})
            turn = response.raise_for_status().json()
            assert turn["review"] is not None, turn
            assert turn["order"] is None and turn["error"] is None
            assert (await http.get("/api/orders")).raise_for_status().json() == []
            [item] = turn["cart"]["items"]
            summary = turn["review"]["summary"]
            assert summary["total"] <= profile["budget"]
            if intent_id == 1:
                assert summary["total"] <= 300 and summary["eta_minutes"] <= 30
            if intent_id in {8, 22}:
                assert item["quantity"] == 2 and "Chicken Biryani" in item["name"]
            approved = await http.post("/api/chat", json={
                "message": "yes", "review_id": turn["review"]["review_id"]
            })
            assert approved.raise_for_status().json()["order"]["summary"] == summary

    asyncio.run(exercise())


def test_browsing_and_unavailable_dishes_do_not_change_the_cart(local_chat):
    base_url, _, _ = local_chat

    async def exercise():
        async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
            token = (await http.post("/api/eval/token", json=PROFILE)).raise_for_status().json()["token"]
            http.headers["Authorization"] = f"Bearer {token}"
            for message in (
                "Suggest chicken biryani for two", "order 10 paneer biryanis for the office"
            ):
                response = await http.post("/api/chat", json={"message": message})
                turn = response.raise_for_status().json()
                assert turn["cart"]["revision"] == 0 and turn["review"] is None
                assert not any(tool["name"] == "add_to_cart" for tool in turn["tools"])

    asyncio.run(exercise())


def test_swap_requires_specific_consent_and_failed_swap_leaves_original_cart(local_chat):
    base_url, _, _ = local_chat

    async def exercise():
        async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
            token = (await http.post("/api/eval/token", json=PROFILE)).raise_for_status().json()["token"]
            http.headers["Authorization"] = f"Bearer {token}"

            async def chat(message, review_id=None):
                response = await http.post("/api/chat", json={"message": message, "review_id": review_id})
                return response.raise_for_status().json()

            added = await chat("Add Fruit Custard Special D0562 for two")
            declined = await chat("Swap the custard for peanut chikki")
            assert declined["cart"] == added["cart"] and declined["review"] is None
            assert "D0558" in declined["reply"]
            refused = await chat("D0558")
            assert refused["error"] == "allergen_conflict"
            assert refused["cart"] == added["cart"]

            swap = await chat("Swap the custard for Gulab Jamun")
            assert swap["cart"] == added["cart"] and swap["review"] is None
            assert "D0569" in swap["reply"]
            expired_approval = await chat("yes", added["review"]["review_id"])
            assert expired_approval["cart"] == added["cart"] and expired_approval["order"] is None
            revised = await chat("D0569")
            [item] = revised["cart"]["items"]
            assert item["dish_id"] == "D0569" and item["quantity"] == 2
            assert revised["cart"]["revision"] == added["cart"]["revision"] + 1
            assert revised["review"] is not None and revised["order"] is None
            assert (await http.get("/api/orders")).raise_for_status().json() == []

    asyncio.run(exercise())


def test_milder_swap_is_proposed_then_applied_through_mcp(local_chat):
    base_url, model, _ = local_chat

    async def exercise():
        async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
            response = await http.post("/api/eval/token", json={**PROFILE, "budget": 500})
            token = response.raise_for_status().json()["token"]
            http.headers["Authorization"] = f"Bearer {token}"
            async with connect_mcp(f"{base_url}/mcp", token) as mcp:
                original = await mcp.call_tool("add_to_cart", {"dish_id": "D0259"})
                original_cart = original.structured_content
                assert not original.is_error

                response = await http.post("/api/chat", json={
                    "message": "Swap the paneer for something less spicy"
                })
                proposed = response.raise_for_status().json()
                assert proposed["cart"] == original_cart and proposed["review"] is None
                choice = re.search(r"Reply with (D\d{4})", proposed["reply"])
                assert choice is not None, proposed
                replacement_id = choice[1]

                menu = await mcp.call_tool("get_menu", {"restaurant_id": original_cart["restaurant_id"]})
                dishes = {dish["id"]: dish for dish in menu.structured_content["dishes"]}
                assert dishes[replacement_id]["spice_level"] < dishes["D0259"]["spice_level"]

                response = await http.post("/api/chat", json={"message": replacement_id})
                revised = response.raise_for_status().json()
                assert revised["cart"]["items"][0]["dish_id"] == replacement_id
                assert revised["review"] is not None and revised["order"] is None
                assert (await http.get("/api/orders")).raise_for_status().json() == []

    asyncio.run(exercise())
    assert not model.requests


def _completion_with_calls(tool_calls):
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


class ScriptedModel:
    def __init__(self, responses):
        self.chat = self
        self.completions = self
        self._responses = list(responses)
        self.requests = []
        self.kwargs = []

    async def close(self):
        pass

    async def create(self, *, messages, tools, **kwargs):
        self.requests.append(list(messages))
        self.kwargs.append(kwargs)
        return self._responses.pop(0)


def _run_scripted_turn(responses, message, *, request_limit=10, profile=None):
    model = ScriptedModel(responses)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        chat = ChatController(f"{base_url}/mcp", request_limit, lambda: (model, "fake"))
        app = create_app(chat=chat)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started

            async def exercise():
                async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
                    token = (
                        (await http.post("/api/eval/token", json=profile or PROFILE))
                        .raise_for_status()
                        .json()["token"]
                    )
                    http.headers["Authorization"] = f"Bearer {token}"
                    response = await http.post("/api/chat", json={"message": message})
                    return response.raise_for_status().json()

            return asyncio.run(exercise()), model
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()


def test_invalid_tool_error_categories():
    multiple, multiple_model = _run_scripted_turn(
        [
            _completion_with_calls(
                [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "preview_order", "arguments": "{}"},
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "preview_order", "arguments": "{}"},
                    },
                ]
            ),
            _completion_with_calls(
                [
                    {
                        "id": "call_3",
                        "type": "function",
                        "function": {"name": "preview_order", "arguments": "{}"},
                    },
                    {
                        "id": "call_4",
                        "type": "function",
                        "function": {"name": "preview_order", "arguments": "{}"},
                    },
                ]
            ),
        ],
        "View the preview",
    )
    assert multiple["error"] == "model_multiple_tool_calls"
    assert len(multiple_model.requests) == 2
    assert multiple_model.kwargs[0]["parallel_tool_calls"] is False

    unexpected_type, _ = _run_scripted_turn(
        [
            _completion_with_calls(
                [
                    {
                        "id": "call_1",
                        "type": "custom",
                        "custom": {"name": "preview_order", "input": "{}"},
                    }
                ]
            )
        ],
        "View the preview",
    )
    assert unexpected_type["error"] == "model_unexpected_tool_type"

    unknown_tool, _ = _run_scripted_turn(
        [
            _completion_with_calls(
                [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "hallucinated_tool", "arguments": "{}"},
                    }
                ]
            )
        ],
        "View the preview",
    )
    assert unknown_tool["error"] == "model_unknown_tool"

    duplicate, _ = _run_scripted_turn(
        [
            _completion_with_calls(
                [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "get_menu", "arguments": json.dumps({"restaurant_id": "R023"})},
                    }
                ]
            ),
            _completion_with_calls(
                [
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "get_menu", "arguments": json.dumps({"restaurant_id": "R023"})},
                    }
                ]
            ),
        ],
        "Show the menu for R023",
    )
    assert duplicate["error"] == "model_duplicate_tool_call"


def test_bounded_tool_arg_repair_succeeds_once():
    turn, model = _run_scripted_turn(
        [
            _completion_with_calls(
                [
                    {
                        "id": "call_bad",
                        "type": "function",
                        "function": {
                            "name": "add_to_cart",
                            "arguments": json.dumps({"restaurant_id": "BAD", "dish_id": "D0562"}),
                        },
                    }
                ]
            ),
            _completion_with_calls(
                [
                    {
                        "id": "call_ok",
                        "type": "function",
                        "function": {
                            "name": "add_to_cart",
                            "arguments": json.dumps(
                                {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}
                            ),
                        },
                    }
                ]
            ),
        ],
        "Add Fruit Custard Special D0562",
    )
    assert turn["error"] is None
    assert turn["review"] is not None
    assert turn["cart"]["items"][0]["dish_id"] == "D0562"
    assert len(model.requests) == 2
    assert turn["usage"]["requests"] == 2
    repair_feedback = json.loads(model.requests[1][-1]["content"])
    assert repair_feedback["code"] == "invalid_arguments"
    assert repair_feedback["tool"] == "add_to_cart"


def test_bounded_tool_arg_repair_stops_after_one_retry_and_respects_budget():
    exhausted, exhausted_model = _run_scripted_turn(
        [
            _completion_with_calls(
                [
                    {
                        "id": "call_bad_1",
                        "type": "function",
                        "function": {"name": "add_to_cart", "arguments": "{not-json"},
                    }
                ]
            ),
            _completion_with_calls(
                [
                    {
                        "id": "call_bad_2",
                        "type": "function",
                        "function": {"name": "add_to_cart", "arguments": "{still-bad"},
                    }
                ]
            ),
            _completion_with_calls(
                [
                    {
                        "id": "call_never",
                        "type": "function",
                        "function": {
                            "name": "add_to_cart",
                            "arguments": json.dumps(
                                {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}
                            ),
                        },
                    }
                ]
            ),
        ],
        "Add Fruit Custard Special D0562",
    )
    assert exhausted["error"] == "model_invalid_tool_args"
    assert len(exhausted_model.requests) == 2
    assert exhausted["usage"]["requests"] == 2

    budget_capped, capped_model = _run_scripted_turn(
        [
            _completion_with_calls(
                [
                    {
                        "id": "call_bad",
                        "type": "function",
                        "function": {"name": "add_to_cart", "arguments": "{not-json"},
                    }
                ]
            ),
        ],
        "Add Fruit Custard Special D0562",
        request_limit=1,
    )
    assert budget_capped["error"] == "model_invalid_tool_args"
    assert len(capped_model.requests) == 1
    assert budget_capped["usage"]["requests"] == 1


def test_exact_dish_id_resolves_deterministically_when_model_guesses_wrong_restaurant():
    turn, model = _run_scripted_turn(
        [
            _completion_with_calls(
                [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "add_to_cart",
                            "arguments": json.dumps(
                                {"restaurant_id": "R999", "dish_id": "D0562", "quantity": 1}
                            ),
                        },
                    }
                ]
            )
        ],
        "Add d0562",
    )
    assert turn["error"] is None
    assert turn["review"] is not None
    assert [item["dish_id"] for item in turn["cart"]["items"]] == ["D0562"]
    assert turn["cart"]["restaurant_id"] == "R023"
    assert any(
        tool["name"] == "search_restaurants" and tool["outcome"] == "ok" for tool in turn["tools"]
    )
    system_text = " ".join(m["content"] for m in model.requests[0] if m["role"] == "system")
    assert "D0562 belongs to restaurant R023" in system_text
    assert "Fruit Custard Special" not in system_text


def test_multiple_tool_calls_recovers_once_and_disables_parallel():
    turn, model = _run_scripted_turn(
        [
            _completion_with_calls(
                [
                    {
                        "id": "call_a",
                        "type": "function",
                        "function": {
                            "name": "search_restaurants",
                            "arguments": json.dumps({"diet": "jain", "query": "gluten free"}),
                        },
                    },
                    {
                        "id": "call_b",
                        "type": "function",
                        "function": {
                            "name": "search_restaurants",
                            "arguments": json.dumps({"diet": "jain"}),
                        },
                    },
                ]
            ),
            _completion_with_calls(
                [
                    {
                        "id": "call_c",
                        "type": "function",
                        "function": {
                            "name": "search_restaurants",
                            "arguments": json.dumps({"diet": "jain"}),
                        },
                    }
                ]
            ),
            ChatCompletion.model_validate(
                {
                    "id": "chatcmpl-final",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "fake",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": "Here are Jain options I found.",
                            },
                        }
                    ],
                }
            ),
        ],
        "jain food, gluten free",
    )
    assert turn["error"] is None
    assert turn["reply"] == "Here are Jain options I found."
    assert len(model.requests) == 3
    assert all(call_kwargs["parallel_tool_calls"] is False for call_kwargs in model.kwargs)
    tool_feedback = [m for m in model.requests[1] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_feedback] == ["call_a", "call_b"]
    assert json.loads(tool_feedback[0]["content"])["code"] == "multiple_tool_calls"


def test_chat_spending_limit_syncs_with_commerce_order_limit(monkeypatch):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        monkeypatch.setenv("TWIGGY_INTERNAL_MCP_URL", f"{base_url}/mcp")
        monkeypatch.setenv("TWIGGY_CHAT_MODEL_REQUEST_LIMIT", "0")
        app = create_app()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started

            async def exercise():
                async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
                    token = (
                        (await http.post("/api/eval/token", json=PROFILE))
                        .raise_for_status()
                        .json()["token"]
                    )
                    http.headers["Authorization"] = f"Bearer {token}"
                    await http.post("/api/chat", json={"message": "Find dessert under 150"})
                    status = (await http.get("/api/cart/status")).raise_for_status().json()
                    refused = await http.post(
                        "/api/cart/items", json={"dish_id": "D0562", "quantity": 2}
                    )
                    return status, refused

            status, refused = asyncio.run(exercise())
            assert status["checkout"]["order_limit"] == 150
            assert refused.status_code == 422
            assert refused.json()["detail"]["code"] == "order_limit_exceeded"
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()
