import asyncio
import json
import re
from uuid import UUID

import httpx
import httpx2
from jsonschema import validate

from tests.helpers import ScriptedModel, requires_catalog, run_server, tool_call_completion
from twiggy_genie.app import create_app
from twiggy_genie.chat import ChatController
from twiggy_genie.experiment import APPROVE, DEMO_CUSTARD, PROFILE
from twiggy_genie.mcp_client import connect_mcp

pytestmark = requires_catalog

WEB_TOKEN = "eyJ.local-signed-in-customer.test"
WEB_OWNER = UUID("1f000000-0000-4000-8000-000000000001")


def _check_safe_prompt(messages, tools, _kwargs):
    names = {tool["function"]["name"] for tool in tools}
    assert "place_order" not in names
    serialized = json.dumps(messages)
    assert "confirmation_id" not in serialized
    assert "Baker Street" not in serialized


def test_signed_in_chat_stream_and_mcp_share_the_pune_cart(monkeypatch):
    def check_menu_and_prompt(messages, tools, kwargs):
        _check_safe_prompt(messages, tools, kwargs)
        if messages[-1]["role"] == "tool":
            assert messages[-2]["tool_calls"][0]["extra_content"] == {
                "google": {"thought_signature": "fake-signature"}
            }
            menu = json.loads(messages[-1]["content"])
            assert "description" not in menu["restaurant"]
            assert menu["dishes"][0]["id"] == "D0562"

    model = ScriptedModel(
        [
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0558", "quantity": 1}),
            tool_call_completion(
                "get_menu",
                {"restaurant_id": "R023", "query": "D0562"},
                extra_content={"google": {"thought_signature": "fake-signature"}},
            ),
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}),
            tool_call_completion("update_cart", {"dish_id": "D0562", "quantity": 2}),
        ],
        on_request=check_menu_and_prompt,
    )

    def supabase(request):
        if request.headers["Authorization"] != f"Bearer {WEB_TOKEN}":
            return httpx.Response(401)
        if request.url.path == "/auth/v1/user":
            return httpx.Response(200, json={"id": str(WEB_OWNER)})
        assert request.url.path == "/rest/v1/customer_profiles"
        return httpx.Response(200, json=[{**PROFILE, "user_id": str(WEB_OWNER)}])

    monkeypatch.setenv("SUPABASE_URL", "https://test.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")

    def make_app(base_url: str):
        return create_app(
            chat=ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake")),
            supabase_transport=httpx.MockTransport(supabase),
        )

    with run_server(make_app) as base_url:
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
                        assert "confirmation_id" not in line.replace(
                            '"confirmation_id":"[REDACTED]"', ""
                        )
                        assert WEB_TOKEN not in line
                        assert "Baker Street" not in line
                    events = [json.loads(line) for line in lines]
                    assert events[0]["type"] == "tool"
                    assert events[0]["tool"]["name"] == "view_cart"
                    assert events[0]["tool"]["outcome"] == "ok"
                    assert events[-1]["type"] == "reply"
                    chunks = [event["text"] for event in events if event["type"] == "reply_delta"]
                    assert "".join(chunks) == events[-1]["turn"]["reply"]
                    return events[:-1], events[-1]["turn"]

                events, blocked = await stream("Add peanut chikki from Chaat Point 23")
                assert any(event.get("tool", {}).get("outcome") == "allergen_conflict" for event in events)
                first_reply = next(i for i, event in enumerate(events) if event["type"] == "reply_delta")
                alternatives = next(
                    i for i, event in enumerate(events)
                    if event.get("tool", {}).get("name") == "search_restaurants"
                )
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


def test_only_exact_approval_of_current_review_can_place_concurrently():
    model = ScriptedModel(
        [
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}),
            tool_call_completion("place_order", {"confirmation_id": "made-up"}),
            tool_call_completion("preview_order", {}),
        ],
        on_request=_check_safe_prompt,
    )

    with run_server(
        lambda base_url: create_app(chat=ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake")))
    ) as base_url:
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
                    assert "confirmation_id" not in response.text.replace(
                        '"confirmation_id":"[REDACTED]"', ""
                    )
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


def test_chat_high_value_review_requires_a_distinct_second_approval():
    model = ScriptedModel([tool_call_completion("preview_order", {})], on_request=_check_safe_prompt)

    with run_server(
        lambda base_url: create_app(chat=ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake")))
    ) as base_url:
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


def test_swap_requires_specific_consent_and_failed_swap_leaves_original_cart():
    model = ScriptedModel(
        [
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}),
            tool_call_completion(
                "update_cart",
                {"dish_id": "D0562", "quantity": 1, "replacement_dish_id": "D0558"},
            ),
            tool_call_completion(
                "update_cart",
                {"dish_id": "D0562", "quantity": 1, "replacement_dish_id": "D0569"},
            ),
        ],
        on_request=_check_safe_prompt,
    )

    with run_server(
        lambda base_url: create_app(chat=ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake")))
    ) as base_url:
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
                assert "D0558" not in declined["reply"]
                assert "Peanut Chikki" in declined["reply"]
                assert declined["reply"].endswith("Say yes to confirm.")
                refused = await chat("yes")
                assert refused["error"] == "allergen_conflict"
                assert refused["cart"] == added["cart"]

                swap = await chat("Swap the custard for Gulab Jamun")
                assert swap["cart"] == added["cart"] and swap["review"] is None
                assert "D0569" not in swap["reply"]
                assert "Gulab Jamun" in swap["reply"]
                assert swap["reply"].endswith("Say yes to confirm.")
                revised = await chat("yes", added["review"]["review_id"])
                [item] = revised["cart"]["items"]
                assert item["dish_id"] == "D0569" and item["quantity"] == 2
                assert revised["cart"]["revision"] == added["cart"]["revision"] + 1
                assert revised["review"] is not None and revised["order"] is None
                assert (await http.get("/api/orders")).raise_for_status().json() == []

        asyncio.run(exercise())


def test_milder_swap_is_proposed_then_applied_through_mcp():
    model = ScriptedModel([])

    with run_server(
        lambda base_url: create_app(chat=ChatController(f"{base_url}/mcp", 40, lambda: (model, "fake")))
    ) as base_url:
        async def exercise():
            async with httpx2.AsyncClient(base_url=base_url, trust_env=False) as http:
                response = await http.post("/api/eval/token", json={**PROFILE, "budget": 500})
                token = response.raise_for_status().json()["token"]
                http.headers["Authorization"] = f"Bearer {token}"
                async with connect_mcp(f"{base_url}/mcp", token) as mcp:
                    original = await mcp.call_tool("add_to_cart", {"dish_id": "D0259"})
                    original_cart = original.structured_content
                    assert not original.is_error

                    response = await http.post(
                        "/api/chat", json={"message": "Swap the paneer for something less spicy"}
                    )
                    proposed = response.raise_for_status().json()
                    assert proposed["cart"] == original_cart and proposed["review"] is None
                    assert re.search(r"\bD\d{4}\b", proposed["reply"]) is None, proposed
                    assert proposed["reply"].endswith("Say yes to confirm."), proposed

                    menu = await mcp.call_tool("get_menu", {"restaurant_id": original_cart["restaurant_id"]})
                    dishes = {dish["id"]: dish for dish in menu.structured_content["dishes"]}

                    response = await http.post("/api/chat", json={"message": "yes"})
                    revised = response.raise_for_status().json()
                    replacement_id = revised["cart"]["items"][0]["dish_id"]
                    assert replacement_id != "D0259"
                    assert dishes[replacement_id]["spice_level"] < dishes["D0259"]["spice_level"]
                    assert revised["review"] is not None and revised["order"] is None
                    assert (await http.get("/api/orders")).raise_for_status().json() == []

        asyncio.run(exercise())
        assert not model.requests
