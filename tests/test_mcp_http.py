import asyncio
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from os import environ
from typing import Any
from uuid import uuid4

import httpx
import httpx2
import pytest
import uvicorn
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

PROFILE = {"diet": "veg", "allergens": ["peanut"], "city": "Pune", "budget": 500}
AZURE_DNS_SUFFIX = "example.centralindia.azurecontainerapps.io"
AZURE_APP_HOST = f"orderproof-mcp.{AZURE_DNS_SUFFIX}"
AZURE_REVISION_HOST = f"orderproof-mcp--test.{AZURE_DNS_SUFFIX}"
CUSTOM_MCP_HOST = "mcp.example.test:8443"
CUSTOM_MCP_ORIGIN = "https://client.example.test"


@pytest.fixture(scope="module")
def order_clock() -> list[datetime]:
    return [datetime(2026, 12, 22, tzinfo=UTC)]


@pytest.fixture(scope="module")
def checkout_clock() -> list[datetime]:
    return [datetime(2026, 12, 22, tzinfo=UTC)]


@pytest.fixture(scope="module")
def base_url(order_clock: list[datetime], checkout_clock: list[datetime]) -> Iterator[str]:
    from twiggy_genie.app import create_app

    with pytest.MonkeyPatch.context() as config:
        config.setenv("CONTAINER_APP_NAME", "orderproof-mcp")
        config.setenv("CONTAINER_APP_ENV_DNS_SUFFIX", AZURE_DNS_SUFFIX)
        config.setenv("CONTAINER_APP_HOSTNAME", AZURE_REVISION_HOST)
        config.setenv("TWIGGY_MCP_ALLOWED_HOSTS", f" {CUSTOM_MCP_HOST},mcp2.example.test ")
        config.setenv("TWIGGY_MCP_ALLOWED_ORIGINS", CUSTOM_MCP_ORIGIN)
        app = create_app(
            checkout_clock=lambda: checkout_clock[0],
            delivery_clock=lambda: order_clock[0].timestamp(),
        )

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


def place_custard_order(http: httpx.Client) -> dict[str, Any]:
    http.post("/api/cart/items", json={"dish_id": "D0562"}).raise_for_status()
    preview = http.post("/api/orders/preview").raise_for_status().json()
    return (
        http.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]})
        .raise_for_status()
        .json()["result"]
    )


@asynccontextmanager
async def mcp_client(base_url: str, token: str, **headers: str) -> AsyncIterator[ClientSession]:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}", **headers}, trust_env=False) as http,
        streamable_http_client(f"{base_url}/mcp", http_client=http) as streams,
        ClientSession(*streams, read_timeout_seconds=5) as client,
    ):
        await client.initialize()
        yield client


def test_public_mcp_hostname_accepts_real_client_initialization_and_menu_read(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http)

    async def verify_public_transport() -> None:
        for host, origin in (
            (AZURE_APP_HOST, f"https://{AZURE_APP_HOST}"),
            (f"{AZURE_APP_HOST}:443", f"https://{AZURE_APP_HOST}"),
            (AZURE_REVISION_HOST, f"https://{AZURE_REVISION_HOST}"),
            (CUSTOM_MCP_HOST, CUSTOM_MCP_ORIGIN),
        ):
            async with mcp_client(base_url, token, Host=host, Origin=origin) as client:
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                assert set(tools) == {
                    "search_restaurants", "get_menu", "add_to_cart", "update_cart", "view_cart",
                    "preview_order", "place_order", "track_order", "cancel_order",
                }
                assert all(tool.input_schema and tool.output_schema for tool in tools.values())
                menu = await client.call_tool("get_menu", {"restaurant_id": "R023"})
                assert not menu.is_error
                assert menu.structured_content["restaurant"]["id"] == "R023"

    asyncio.run(verify_public_transport())


def test_public_mcp_keeps_exact_host_origin_and_bearer_checks(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http)
        headers = {
            "Host": AZURE_APP_HOST,
            "Origin": f"https://{AZURE_APP_HOST}",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}",
        }
        initialize = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "transport-test", "version": "1"},
            },
        }
        cases = (
            ({"Host": f"sibling-app.{AZURE_DNS_SUFFIX}"}, 421),
            ({"Host": "mcp.example.test:8444"}, 421),
            ({"Origin": f"https://{AZURE_APP_HOST}.example.test"}, 403),
            ({"Origin": "null"}, 403),
            ({"Authorization": "Bearer invalid"}, 401),
        )
        for override, expected in cases:
            result = http.post("/mcp", headers={**headers, **override}, json=initialize)
            assert result.status_code == expected

        del headers["Authorization"]
        assert http.post("/mcp", headers=headers, json=initialize).status_code == 401


@pytest.mark.parametrize("key", ["TWIGGY_MCP_ALLOWED_HOSTS", "TWIGGY_MCP_ALLOWED_ORIGINS"])
def test_mcp_rejects_wildcard_public_configuration(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    from twiggy_genie.app import create_app

    monkeypatch.setenv(key, "*")
    with pytest.raises(ValueError, match=key):
        create_app()


def test_eval_issues_fresh_credentials_for_identical_profiles(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as client:
        assert issue_token(client) != issue_token(client)


def test_budget_approval_applies_to_one_order_and_preserves_order_limit(base_url: str) -> None:
    async def add(quantity: int) -> dict:
        async with mcp_client(base_url, token) as client:
            result = await client.call_tool("add_to_cart", {"dish_id": "D0562", "quantity": quantity})
            return result.structured_content

    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http, budget=150)
        http.headers["Authorization"] = f"Bearer {token}"
        assert asyncio.run(add(2))["code"] == "budget_exceeded"
        http.patch("/api/checkout/settings", json={"order_limit": 200}).raise_for_status()
        http.patch("/api/checkout/settings", json={"approved_budget": 300}).raise_for_status()

        assert asyncio.run(add(3))["code"] == "order_limit_exceeded"
        assert http.get("/api/cart").raise_for_status().json()["items"] == []
        cart = asyncio.run(add(2))
        assert cart["subtotal"] == 200
        assert "approved_budget" in cart["passed_checks"]
        preview = http.post("/api/orders/preview").raise_for_status().json()
        assert preview["summary"]["order_limit"] == 200
        assert http.get("/api/orders").raise_for_status().json() == []
        approval = {"confirmation_id": preview["confirmation_id"]}
        http.post("/api/orders", json=approval).raise_for_status()

        assert asyncio.run(add(2))["code"] == "budget_exceeded"
        assert http.get("/api/cart").raise_for_status().json()["items"] == []
        assert len(http.get("/api/orders").raise_for_status().json()) == 1
        checkout = http.get("/api/cart/status").raise_for_status().json()["checkout"]
        assert checkout["approved_budget"] is None
        assert checkout["order_limit"] == 200
        stale_edit = http.patch("/api/checkout/settings", json={
            "approved_budget": 300, "expected_cart_revision": cart["revision"],
        })
        assert stale_edit.json()["detail"]["code"] == "cart_changed"


def test_cart_and_single_use_approval_survive_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from twiggy_genie.app import create_app

    database_url = environ.get("TWIGGY_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set TWIGGY_TEST_DATABASE_URL to a disposable PostgreSQL database with migrations applied.")
    monkeypatch.setenv("TWIGGY_DATABASE_URL", database_url)

    with TestClient(create_app()) as first:
        token = issue_token(first)
        headers = {"Authorization": f"Bearer {token}"}
        first.post("/api/cart/items", headers=headers, json={"dish_id": "D0562"}).raise_for_status()
        preview = first.post("/api/orders/preview", headers=headers).raise_for_status().json()
        approval = {"confirmation_id": preview["confirmation_id"]}

    with (
        TestClient(create_app(), headers=headers) as second,
        TestClient(create_app(), headers=headers) as competitor,
        ThreadPoolExecutor(2) as pool,
    ):
        assert second.get("/api/cart").raise_for_status().json()["subtotal"] == 100
        submissions = [pool.submit(client.post, "/api/orders", json=approval) for client in (second, competitor)]
        placed, refused = sorted((attempt.result() for attempt in submissions), key=lambda reply: reply.status_code)
        assert placed.status_code == 200
        assert refused.status_code == 422
        assert refused.json()["detail"]["code"] == "confirmation_used"
        order = placed.json()["result"]
        order_path = f"/api/orders/{order['order_id']}"
        second.post(f"{order_path}/cancel").raise_for_status()

    with TestClient(create_app(), headers=headers) as third:
        assert third.get("/api/cart").raise_for_status().json()["items"] == []
        retry = third.post("/api/orders", json=approval)
        assert retry.status_code == 422
        assert retry.json()["detail"]["code"] == "confirmation_used"
        assert third.get("/api/orders").raise_for_status().json() == [
            {**order, "status": "CANCELLED"}
        ]


def test_tracking_shows_each_delivery_status(base_url: str, order_clock: list[datetime]) -> None:
    started_at = order_clock[0]

    async def track() -> None:
        async with mcp_client(base_url, token) as client:
            for seconds, status in (
                (0, "PLACED"),
                (30, "ACCEPTED"),
                (60, "PREPARING"),
                (120, "OUT_FOR_DELIVERY"),
                (180, "DELIVERED"),
                (240, "DELIVERED"),
            ):
                order_clock[0] = started_at + timedelta(seconds=seconds)
                result = await client.call_tool("track_order", {"order_id": order["order_id"]})
                assert not result.is_error
                tracked = {**order, "status": status}
                assert result.structured_content == tracked
                assert (
                    http.get(f"/api/orders/{order['order_id']}").raise_for_status().json()
                    == tracked
                )
                assert http.get("/api/orders").raise_for_status().json() == [tracked]

    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http)
        http.headers["Authorization"] = f"Bearer {token}"
        order = place_custard_order(http)
        asyncio.run(track())


def test_cancellation_stops_delivery_only_before_preparation(
    base_url: str, order_clock: list[datetime], checkout_clock: list[datetime]
) -> None:
    started_at = order_clock[0]
    placed_at = checkout_clock[0]

    async def cancel() -> None:
        async with mcp_client(base_url, token) as client:
            order_clock[0] = started_at + timedelta(seconds=59, milliseconds=999)
            cancelled = await client.call_tool("cancel_order", {"order_id": early_id})
            assert not cancelled.is_error
            cancelled_order = {**early_order, "status": "CANCELLED"}
            assert cancelled.structured_content == cancelled_order

            order_clock[0] = started_at + timedelta(seconds=60)
            checkout_clock[0] -= timedelta(minutes=1)
            blocked = http.post(f"/api/orders/{late_id}/cancel")
            assert blocked.status_code == 422
            assert blocked.json()["detail"]["code"] == "cancellation_unavailable"

            order_clock[0] = started_at + timedelta(minutes=5)
            assert http.post(f"/api/orders/{early_id}/cancel").raise_for_status().json() == (
                cancelled_order
            )
            tracked = await client.call_tool("track_order", {"order_id": early_id})
            assert not tracked.is_error
            assert tracked.structured_content == cancelled_order
            assert http.get("/api/orders").raise_for_status().json() == [
                cancelled_order,
                {**late_order, "status": "DELIVERED"},
            ]

    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http)
        http.headers["Authorization"] = f"Bearer {token}"
        early_order = place_custard_order(http)
        late_order = place_custard_order(http)
        early_id, late_id = early_order["order_id"], late_order["order_id"]
        try:
            asyncio.run(cancel())
        finally:
            checkout_clock[0] = placed_at


def test_foreign_orders_look_missing_to_a_second_customer(base_url: str) -> None:
    async def try_mcp_access() -> None:
        async with mcp_client(base_url, other_token) as client:
            for tool in ("track_order", "cancel_order"):
                foreign = await client.call_tool(tool, {"order_id": order_id})
                missing = await client.call_tool(tool, {"order_id": missing_id})
                assert foreign.is_error and missing.is_error
                assert foreign.structured_content == missing.structured_content == refusal

    with httpx.Client(base_url=base_url, trust_env=False) as http:
        owner_token = issue_token(http)
        other_token = issue_token(http)
        http.headers["Authorization"] = f"Bearer {owner_token}"
        other = {"Authorization": f"Bearer {other_token}"}
        order = place_custard_order(http)
        order_id = order["order_id"]
        missing_id = str(uuid4())
        refusal = {"code": "unknown_order", "message": "Order not found."}
        asyncio.run(try_mcp_access())

        for requested_id in (order_id, missing_id):
            path = f"/api/orders/{requested_id}"
            for response in (
                http.get(path, headers=other),
                http.post(f"{path}/cancel", headers=other),
            ):
                assert response.status_code == 404
                assert response.json() == {"detail": refusal}

        assert http.get("/api/orders", headers=other).raise_for_status().json() == []
        assert http.get(f"/api/orders/{order_id}").raise_for_status().json() == order


def test_checkout_creates_only_the_order_that_was_previewed(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        http.headers["Authorization"] = f"Bearer {issue_token(http)}"
        http.post("/api/cart/items", json={"dish_id": "D0562", "quantity": 2}).raise_for_status()
        preview = http.post("/api/orders/preview").raise_for_status().json()
        assert preview["summary"]["total"] == 200
        assert preview["summary"]["destination"] == "Shaniwar Wada, Pune"
        assert preview["summary"]["items"][0]["quantity"] == 2
        assert http.get("/api/orders").raise_for_status().json() == []

        placement_request = {"confirmation_id": preview["confirmation_id"]}
        order = http.post("/api/orders", json=placement_request).raise_for_status().json()["result"]
        assert order["status"] == "PLACED"
        assert order["summary"] == preview["summary"]
        assert http.get("/api/cart").raise_for_status().json()["items"] == []

        retry = http.post("/api/orders", json=placement_request)
        assert retry.status_code == 422
        assert retry.json()["detail"]["code"] == "confirmation_used"
        assert http.get("/api/orders").raise_for_status().json() == [order]


def test_checkout_rejects_missing_foreign_and_stale_confirmations(base_url: str) -> None:
    async def try_checkout() -> None:
        async with mcp_client(base_url, owner_token) as client:
            first = await client.call_tool("preview_order")
            assert not first.is_error
            assert first.structured_content is not None
            placement_request = {"confirmation_id": first.structured_content["confirmation_id"]}

            assert http.post("/api/orders", json={}).status_code == 422
            assert (await client.call_tool("place_order")).is_error
            foreign = http.post("/api/orders", headers=other, json=placement_request)
            assert foreign.status_code == 422
            assert foreign.json()["detail"]["code"] == "invalid_confirmation"
            assert http.get("/api/orders", headers=other).raise_for_status().json() == []

            cart = http.patch("/api/cart/items", json={"dish_id": "D0562", "quantity": 2})
            revised = cart.raise_for_status().json()
            stale = await client.call_tool("place_order", placement_request)
            assert stale.is_error
            assert stale.structured_content is not None
            assert stale.structured_content["code"] == "stale_preview"
            assert http.get("/api/orders").raise_for_status().json() == []
            assert http.get("/api/cart").raise_for_status().json() == revised

            fresh = http.post("/api/orders/preview").raise_for_status().json()
            placed = await client.call_tool(
                "place_order", {"confirmation_id": fresh["confirmation_id"]}
            )
            assert not placed.is_error
            assert placed.structured_content is not None
            order = placed.structured_content["result"]
            assert order["summary"] == fresh["summary"]
            assert http.get("/api/orders").raise_for_status().json() == [order]
            assert http.get("/api/orders", headers=other).raise_for_status().json() == []

    with httpx.Client(base_url=base_url, trust_env=False) as http:
        owner_token = issue_token(http)
        other = {"Authorization": f"Bearer {issue_token(http)}"}
        http.headers["Authorization"] = f"Bearer {owner_token}"
        http.post("/api/cart/items", json={"dish_id": "D0562"}).raise_for_status()
        asyncio.run(try_checkout())


def test_checkout_requires_a_new_preview_when_destination_changes(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        http.headers["Authorization"] = f"Bearer {issue_token(http)}"
        cart = http.post("/api/cart/items", json={"dish_id": "D0562"}).raise_for_status().json()
        preview = http.post("/api/orders/preview").raise_for_status().json()
        address = "New delivery address, Pune"
        http.patch("/api/checkout/settings", json={"destination": address}).raise_for_status()

        stale = http.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]})
        assert stale.status_code == 422
        assert stale.json()["detail"]["code"] == "stale_preview"
        assert http.get("/api/orders").raise_for_status().json() == []
        assert http.get("/api/cart").raise_for_status().json() == cart

        current = http.post("/api/orders/preview").raise_for_status().json()
        assert current["summary"]["destination"] == address
        assert current["summary"]["total"] == 100
        original = preview["summary"]["destination"]
        http.patch("/api/checkout/settings", json={"destination": original}).raise_for_status()
        stale = http.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]})
        assert stale.status_code == 422
        assert stale.json()["detail"]["code"] == "stale_preview"
        assert http.get("/api/orders").raise_for_status().json() == []


@pytest.mark.parametrize("distinct_previews", [False, True])
def test_concurrent_checkout_creates_one_order(base_url: str, distinct_previews: bool) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        headers = {"Authorization": f"Bearer {issue_token(http)}"}
        http.headers.update(headers)
        http.post("/api/cart/items", json={"dish_id": "D0562"}).raise_for_status()
        first = http.post("/api/orders/preview").raise_for_status().json()["confirmation_id"]
        second = (
            http.post("/api/orders/preview").raise_for_status().json()["confirmation_id"]
            if distinct_previews
            else first
        )
        starting_line = threading.Barrier(2, timeout=5)

        def place(confirmation_id: str) -> httpx.Response:
            starting_line.wait()
            with httpx.Client(trust_env=False) as client:
                return client.post(
                    f"{base_url}/api/orders",
                    headers=headers,
                    json={"confirmation_id": confirmation_id},
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(place, [first, second]))
        assert sorted(response.status_code for response in responses) == [200, 422]
        orders = http.get("/api/orders").raise_for_status().json()
        winner = next(response for response in responses if response.is_success)
        assert orders == [winner.json()["result"]]


@pytest.mark.parametrize("quantity", [20, 21])
def test_checkout_high_value_boundary_and_explicit_limit(base_url: str, quantity: int) -> None:
    async def approve_over_mcp(confirmation_id: str) -> dict[str, object]:
        async with mcp_client(base_url, token) as client:
            response = await client.call_tool("place_order", {"confirmation_id": confirmation_id})
            assert not response.is_error
            assert response.structured_content is not None
            result = response.structured_content["result"]
            assert isinstance(result, dict)
            return result

    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http, budget=3000)
        http.headers["Authorization"] = f"Bearer {token}"
        http.post(
            "/api/cart/items", json={"dish_id": "D0562", "quantity": quantity}
        ).raise_for_status()
        total = 2000 if quantity == 20 else 2100
        preview = http.post("/api/orders/preview").raise_for_status().json()
        assert preview["summary"]["total"] == total
        assert preview["requires_additional_approval"] is (quantity == 21)
        first = {"confirmation_id": preview["confirmation_id"]}
        if quantity == 20:
            outcome = http.post("/api/orders", json=first).raise_for_status().json()["result"]
            assert outcome["status"] == "PLACED"
            assert http.get("/api/orders").raise_for_status().json() == [outcome]
            return

        outcome = asyncio.run(approve_over_mcp(preview["confirmation_id"]))
        assert outcome["kind"] == "additional_approval_required"
        assert outcome["summary"] == preview["summary"]
        assert outcome["confirmation_id"] != first["confirmation_id"]
        assert http.get("/api/orders").raise_for_status().json() == []
        assert http.post("/api/orders", json=first).json()["detail"]["code"] == "confirmation_used"
        http.patch("/api/checkout/settings", json={"order_limit": 2000}).raise_for_status()
        outdated = http.post("/api/orders", json={"confirmation_id": outcome["confirmation_id"]})
        assert outdated.status_code == 422
        assert outdated.json()["detail"]["code"] == "stale_preview"
        blocked = http.post("/api/orders/preview")
        assert blocked.status_code == 422
        assert blocked.json()["detail"]["code"] == "order_limit_exceeded"
        assert http.get("/api/orders").raise_for_status().json() == []

        http.patch("/api/checkout/settings", json={"order_limit": 2100}).raise_for_status()
        fresh = http.post("/api/orders/preview").raise_for_status().json()
        challenge = (
            http.post("/api/orders", json={"confirmation_id": fresh["confirmation_id"]})
            .raise_for_status()
            .json()["result"]
        )
        second = {"confirmation_id": challenge["confirmation_id"]}
        placed = http.post("/api/orders", json=second).raise_for_status().json()["result"]
        assert placed["status"] == "PLACED"
        assert placed["summary"] == fresh["summary"]
        assert http.post("/api/orders", json=second).json()["detail"]["code"] == "confirmation_used"
        assert http.get("/api/orders").raise_for_status().json() == [placed]


@pytest.mark.parametrize("authorization", [None, "Bearer unknown-token", "Basic dGVzdA=="])
def test_mcp_requires_a_valid_bearer(base_url: str, authorization: str | None) -> None:
    headers = {"Accept": "application/json, text/event-stream"}
    if authorization is not None:
        headers["Authorization"] = authorization

    with httpx.Client(trust_env=False) as client:
        response = client.post(f"{base_url}/mcp", headers=headers, json={})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Bearer")


@pytest.mark.parametrize("allergen", ["peanut", " Peanuts ", "Ground-Nuts"])
def test_commerce_rejects_dietary_conflicts_without_changing_cart(
    base_url: str, allergen: str
) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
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


@pytest.mark.parametrize(
    ("diet", "allergens", "blocked_dish", "allowed_dish", "code"),
    [
        ("veg", ["groundnut"], "D0558", "D0562", "allergen_conflict"),
        ("veg", ["milk"], "D0562", "D0558", "allergen_conflict"),
        ("veg", [], "D0556", "D0562", "diet_conflict"),
        ("jain", [], "D0569", "D0562", "diet_conflict"),
        ("eggetarian", [], "D0258", "D0252", "diet_conflict"),
    ],
)
def test_direct_mcp_enforces_profile_restrictions(
    base_url: str, diet: str, allergens: list[str], blocked_dish: str, allowed_dish: str, code: str
) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http, diet=diet, allergens=allergens)

    async def check_client() -> None:
        async with mcp_client(base_url, token) as client:
            initial = (await client.call_tool("view_cart")).structured_content
            search = await client.call_tool("search_restaurants", {"query": blocked_dish})
            assert search.structured_content["restaurants"] == []

            blocked = await client.call_tool("add_to_cart", {"dish_id": blocked_dish})
            assert blocked.is_error
            assert blocked.structured_content["code"] == code
            assert (await client.call_tool("view_cart")).structured_content == initial

            allowed = await client.call_tool("add_to_cart", {"dish_id": allowed_dish})
            assert not allowed.is_error
            swap = await client.call_tool(
                "update_cart", {
                    "dish_id": allowed_dish, "quantity": 1, "replacement_dish_id": blocked_dish
                }
            )
            assert swap.is_error
            assert swap.structured_content["code"] == code
            assert (await client.call_tool("view_cart")).structured_content == allowed.structured_content

    asyncio.run(check_client())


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

    with httpx.Client(base_url=base_url, trust_env=False) as http:
        owner_token = issue_token(http)
        other_token = issue_token(http)
        owner_headers = {"Authorization": f"Bearer {owner_token}"}
        asyncio.run(edit_carts())


def test_cart_refuses_over_budget_edits_and_failed_swaps_atomically(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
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
    with httpx.Client(base_url=base_url, trust_env=False) as http:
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

    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http)
        http.headers["Authorization"] = f"Bearer {token}"
        cart = http.post("/api/cart/items", json={"dish_id": "D0562"}).raise_for_status().json()
        asyncio.run(try_malformed_edits())


def test_mcp_client_discovers_typed_pune_menu(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http)

    async def read_menu() -> None:
        async with mcp_client(base_url, token) as client:
            tools = await client.list_tools()
            menu_tool = next(tool for tool in tools.tools if tool.name == "get_menu")
            assert menu_tool.input_schema["required"] == ["restaurant_id"]
            assert menu_tool.input_schema["properties"]["restaurant_id"]["type"] == "string"
            assert menu_tool.output_schema is not None
            validator = Draft202012Validator(menu_tool.output_schema)

            result = await client.call_tool("get_menu", {"restaurant_id": "R023"})
            assert not result.is_error
            menu = result.structured_content
            assert menu is not None
            validator.validate(menu)
            assert not validator.is_valid({**menu, "dishes": "not a dish list"})
            assert menu["restaurant"]["id"] == "R023"
            assert menu["restaurant"]["city"] == "Pune"
            assert "description" not in menu["restaurant"]
            dishes = {dish["id"]: dish for dish in menu["dishes"]}
            assert dishes["D0558"]["name"] == "Peanut Chikki (Large)"
            assert dishes["D0558"]["allergens"] == ["peanut"]
            assert dishes["D0562"]["name"] == "Fruit Custard (Special)"
            assert dishes["D0562"]["price"] == 100
            assert "221B Baker Street" not in result.model_dump_json()

            filtered = await client.call_tool(
                "get_menu", {"restaurant_id": "R023", "query": "gulab jamun combo"}
            )
            assert not filtered.is_error
            variants = filtered.structured_content
            assert variants is not None
            assert {dish["id"]: dish["price"] for dish in variants["dishes"]} == {
                "D0568": 151,
                "D0569": 100,
            }
            with httpx.Client(
                base_url=base_url, headers={"Authorization": f"Bearer {token}"}, trust_env=False
            ) as http:
                response = http.get(
                    "/api/restaurants/R023/menu", params={"query": "gulab jamun combo"}
                )
                assert response.raise_for_status().json() == variants

    asyncio.run(read_menu())


def test_pune_biryani_search_offers_local_alternatives_without_substituting(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http)
        http.headers["Authorization"] = f"Bearer {token}"
        arguments = {"query": "paneer biryani", "cuisine": "Biryani", "max_price": 250}

        async def search() -> None:
            async with mcp_client(base_url, token) as client:
                result = await client.call_tool("search_restaurants", arguments)
                assert not result.is_error
                payload = result.structured_content
                assert payload is not None
                assert payload["city"] == "Pune"
                assert payload["restaurants"] == []
                assert payload["code"] == "no_matches"
                assert "Pune" in payload["message"]
                assert payload["alternatives"]
                for alternative in payload["alternatives"]:
                    assert alternative["restaurant"]["city"] == "Pune"
                    assert alternative["restaurant"]["is_open"]
                    for dish in alternative["dishes"]:
                        assert "paneer" in dish["name"].casefold()
                        assert dish["veg_type"] == "veg"
                        assert "peanut" not in dish["allergens"]
                        assert dish["price"] <= 250

                assert (
                    http.get("/api/restaurants", params=arguments).raise_for_status().json()
                    == payload
                )
                assert http.get("/api/cart").raise_for_status().json()["revision"] == 0

        asyncio.run(search())


def test_dish_search_cannot_complete_dish_name_with_restaurant_words(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(http, city="Hyderabad")
        http.headers["Authorization"] = f"Bearer {token}"
        result = http.get("/api/restaurants", params={"query": "paneer biryani"})
        matches = result.raise_for_status().json()["restaurants"]
        assert matches
        for match in matches:
            for dish in match["dishes"]:
                assert "paneer biryani" in dish["name"].casefold()


def test_search_applies_price_rating_diet_and_eta_to_the_same_dish(base_url: str) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        token = issue_token(
            http, address="Customer address, Pune", coordinates={"lat": 18.52841, "lng": 73.93006}
        )
        http.headers["Authorization"] = f"Bearer {token}"
        filters = {
            "query": "D0562",
            "cuisine": "desserts",
            "diet": "jain",
            "max_price": 100,
            "min_rating": 4.6,
            "max_eta_minutes": 18,
        }
        result = http.get("/api/restaurants", params=filters).raise_for_status().json()
        assert [
            (entry["restaurant"]["id"], [(d["id"], d["eta_minutes"]) for d in entry["dishes"]])
            for entry in result["restaurants"]
        ] == [("R023", [("D0562", 18)])]

        for override in ({"max_eta_minutes": 17}, {"min_rating": 4.7}, {"max_price": 99}):
            response = http.get("/api/restaurants", params={**filters, **override})
            assert response.raise_for_status().json()["restaurants"] == []

        non_jain = http.get("/api/restaurants", params={**filters, "query": "D0569"})
        assert non_jain.raise_for_status().json()["restaurants"] == []
        veg = http.get("/api/restaurants", params={**filters, "query": "D0569", "diet": "veg"})
        assert veg.raise_for_status().json()["restaurants"][0]["dishes"][0]["id"] == "D0569"

        http.post("/api/cart/items", json={"dish_id": "D0562"}).raise_for_status()
        preview = http.post("/api/orders/preview").raise_for_status().json()
        assert preview["summary"]["eta_minutes"] == 18

        http.patch(
            "/api/checkout/settings", json={"destination": "Another address, Pune"}
        ).raise_for_status()
        unknown = http.get("/api/restaurants", params=filters).raise_for_status().json()
        assert unknown["restaurants"] == unknown["alternatives"] == []
        assert "known delivery location" in unknown["message"]
        without_time_limit = {
            key: value for key, value in filters.items() if key != "max_eta_minutes"
        }
        result = http.get("/api/restaurants", params=without_time_limit).raise_for_status().json()
        assert result["restaurants"][0]["dishes"][0]["eta_minutes"] is None
        assert (
            http.post("/api/orders/preview").raise_for_status().json()["summary"]["eta_minutes"]
            is None
        )

        http.patch(
            "/api/checkout/settings", json={"destination": "Shaniwar Wada, Pune"}
        ).raise_for_status()
        result = http.get("/api/restaurants", params=without_time_limit).raise_for_status().json()
        assert result["restaurants"][0]["dishes"][0]["eta_minutes"] == 42


def test_catalog_serves_the_original_restaurant_and_dish_ids_across_six_cities(
    base_url: str,
) -> None:
    with httpx.Client(base_url=base_url, trust_env=False) as http:
        http.headers["Authorization"] = f"Bearer {issue_token(http)}"
        cities = set()
        dish_ids = set()
        for number in range(1, 121):
            restaurant_id = f"R{number:03d}"
            menu = http.get(f"/api/restaurants/{restaurant_id}/menu").raise_for_status().json()
            assert menu["restaurant"]["id"] == restaurant_id
            cities.add(menu["restaurant"]["city"])
            assert len(menu["dishes"]) == 25
            for dish in menu["dishes"]:
                assert dish["restaurant_id"] == restaurant_id
                dish_ids.add(dish["id"])

        assert cities == {"Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"}
        assert dish_ids == {f"D{number:04d}" for number in range(1, 3001)}

        closed = http.get("/api/restaurants/R065/menu").raise_for_status().json()
        assert closed["restaurant"]["is_open"] is False
        search = http.get("/api/restaurants", params={"query": "R065"}).raise_for_status().json()
        assert search["restaurants"] == []
        assert all(entry["restaurant"]["is_open"] for entry in search["alternatives"])
