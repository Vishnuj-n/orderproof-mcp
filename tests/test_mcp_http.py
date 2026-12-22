import asyncio
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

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


def issue_token(client: httpx.Client, **profile_changes: object) -> str:
    response = client.post("/api/eval/token", json={**PROFILE, **profile_changes})
    response.raise_for_status()
    payload = response.json()
    assert list(payload) == ["token"]
    token = payload["token"]
    assert isinstance(token, str) and token
    return token


@asynccontextmanager
async def mcp_client(base_url: str, token: str) -> AsyncIterator[ClientSession]:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        streamable_http_client(f"{base_url}/mcp", http_client=http) as streams,
        ClientSession(*streams, read_timeout_seconds=5) as client,
    ):
        await client.initialize()
        yield client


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


@pytest.mark.parametrize("allergen", ["peanut", " Peanuts "])
def test_commerce_rejects_dietary_conflicts_without_changing_cart(
    base_url: str, allergen: str
) -> None:
    with httpx.Client(base_url=base_url) as http:
        http.headers["Authorization"] = f"Bearer {issue_token(http, allergens=[allergen])}"
        empty_cart = http.get("/api/cart").raise_for_status().json()

        for dish_id, code in (("D0558", "allergen_conflict"), ("D0556", "diet_conflict")):
            response = http.post("/api/cart/items", json={"dish_id": dish_id})
            assert response.status_code == 422
            assert response.json()["detail"]["code"] == code
            assert http.get("/api/cart").raise_for_status().json() == empty_cart

        cart = http.post("/api/cart/items", json={"dish_id": "D0562"}).raise_for_status().json()
        assert cart["restaurant_id"] == "R023"
        assert cart["subtotal"] == 100
        assert cart["items"][0]["quantity"] == 1


def test_mcp_edits_only_the_callers_cart_and_shares_it_with_commerce(base_url: str) -> None:
    async def edit_carts() -> None:
        async with (
            mcp_client(base_url, owner_token) as owner,
            mcp_client(base_url, other_token) as other,
        ):
            initial = await owner.call_tool("view_cart")
            assert not initial.is_error
            assert initial.structured_content == {
                "restaurant_id": None,
                "items": [],
                "subtotal": 0,
                "revision": 0,
                "passed_checks": [],
            }
            for dish_id, code in (("D0558", "allergen_conflict"), ("D0556", "diet_conflict")):
                blocked = await owner.call_tool("add_to_cart", {"dish_id": dish_id})
                assert blocked.is_error
                assert code in blocked.model_dump_json()
                after = await owner.call_tool("view_cart")
                assert after.structured_content == initial.structured_content

            added = await owner.call_tool("add_to_cart", {"dish_id": "D0562"})
            assert not added.is_error
            assert added.structured_content is not None
            assert added.structured_content["subtotal"] == 100
            changed = await owner.call_tool("update_cart", {"dish_id": "D0562", "quantity": 2})
            assert not changed.is_error
            assert changed.structured_content is not None
            cart = changed.structured_content
            assert cart["subtotal"] == 200
            assert cart["items"][0]["quantity"] == 2
            assert cart["revision"] == 2
            assert set(cart["passed_checks"]) == {
                "diet",
                "listed_allergens",
                "restaurant_open",
                "default_budget",
            }
            assert http.get("/api/cart", headers=owner_headers).raise_for_status().json() == cart

            foreign = await other.call_tool("view_cart")
            assert foreign.structured_content == initial.structured_content
            blocked = await other.call_tool("update_cart", {"dish_id": "D0562", "quantity": 0})
            assert blocked.is_error
            assert "item_not_in_cart" in blocked.model_dump_json()
            response = http.patch(
                "/api/cart/items",
                headers={"Authorization": f"Bearer {other_token}"},
                json={"dish_id": "D0562", "quantity": 0},
            )
            assert response.status_code == 422
            assert response.json()["detail"]["code"] == "item_not_in_cart"
            assert (await owner.call_tool("view_cart")).structured_content == cart

            removed = (
                http.patch(
                    "/api/cart/items",
                    headers=owner_headers,
                    json={"dish_id": "D0562", "quantity": 0},
                )
                .raise_for_status()
                .json()
            )
            assert removed == {**initial.structured_content, "revision": 3}
            assert (await owner.call_tool("view_cart")).structured_content == removed

    with httpx.Client(base_url=base_url) as http:
        owner_token = issue_token(http)
        other_token = issue_token(http)
        owner_headers = {"Authorization": f"Bearer {owner_token}"}
        asyncio.run(edit_carts())


def test_cart_refuses_over_budget_edits_and_failed_swaps_atomically(base_url: str) -> None:
    with httpx.Client(base_url=base_url) as http:
        http.headers["Authorization"] = f"Bearer {issue_token(http, budget=200)}"
        cart = http.post("/api/cart/items", json={"dish_id": "D0562", "quantity": 2})
        original = cart.raise_for_status().json()
        assert original["subtotal"] == 200

        for method, payload, code in (
            ("POST", {"dish_id": "D0562"}, "budget_exceeded"),
            ("PATCH", {"dish_id": "D0562", "quantity": 3}, "budget_exceeded"),
            (
                "PATCH",
                {"dish_id": "D0562", "quantity": 2, "replacement_dish_id": "D0558"},
                "allergen_conflict",
            ),
            (
                "PATCH",
                {"dish_id": "D0562", "quantity": 2, "replacement_dish_id": "D0552"},
                "budget_exceeded",
            ),
            ("POST", {"dish_id": "D0112"}, "restaurant_switch_required"),
            (
                "PATCH",
                {"dish_id": "D0562", "quantity": 1, "replacement_dish_id": "D0112"},
                "restaurant_switch_required",
            ),
        ):
            response = http.request(method, "/api/cart/items", json=payload)
            assert response.status_code == 422
            assert response.json()["detail"]["code"] == code
            assert http.get("/api/cart").raise_for_status().json() == original

        swapped = (
            http.patch(
                "/api/cart/items",
                json={"dish_id": "D0562", "quantity": 1, "replacement_dish_id": "D0559"},
            )
            .raise_for_status()
            .json()
        )
        assert [item["dish_id"] for item in swapped["items"]] == ["D0559"]
        assert swapped["subtotal"] == 100
        http.patch("/api/cart/items", json={"dish_id": "D0559", "quantity": 0}).raise_for_status()
        switched = http.post("/api/cart/items", json={"dish_id": "D0112"}).raise_for_status().json()
        assert switched["restaurant_id"] == "R005"


def test_cart_requires_bearer_and_refuses_closed_restaurants(base_url: str) -> None:
    with httpx.Client(base_url=base_url) as http:
        for method, path in (
            ("GET", "/api/cart"),
            ("POST", "/api/cart/items"),
            ("PATCH", "/api/cart/items"),
        ):
            response = http.request(method, path, headers={"Authorization": "Bearer invalid"})
            assert response.status_code == 401
            assert response.headers["WWW-Authenticate"] == "Bearer"

        http.headers["Authorization"] = f"Bearer {issue_token(http)}"
        response = http.post("/api/cart/items", json={"dish_id": "D1602"})
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "restaurant_closed"
        assert http.get("/api/cart").raise_for_status().json()["revision"] == 0


def test_cart_rejects_unknown_write_arguments_on_both_interfaces(base_url: str) -> None:
    async def try_malformed_edits() -> None:
        async with mcp_client(base_url, token) as client:
            for tool, method, arguments in (
                ("add_to_cart", "POST", {"dish_id": "D0562", "quanity": 2}),
                (
                    "update_cart",
                    "PATCH",
                    {"dish_id": "D0562", "quantity": 0, "replacement_dsh_id": "D0559"},
                ),
            ):
                response = http.request(method, "/api/cart/items", json=arguments)
                assert response.status_code == 422
                result = await client.call_tool(tool, arguments)
                assert result.is_error
                assert "invalid_arguments" in result.model_dump_json()
                assert http.get("/api/cart").raise_for_status().json() == cart

    with httpx.Client(base_url=base_url) as http:
        token = issue_token(http)
        http.headers["Authorization"] = f"Bearer {token}"
        cart = http.post("/api/cart/items", json={"dish_id": "D0562"}).raise_for_status().json()
        asyncio.run(try_malformed_edits())


def test_mcp_client_discovers_typed_pune_menu(base_url: str) -> None:
    with httpx.Client(base_url=base_url) as http:
        token = issue_token(http)

    async def read_menu() -> None:
        async with mcp_client(base_url, token) as client:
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
