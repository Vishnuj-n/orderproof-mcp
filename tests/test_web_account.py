import json
from os import environ
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.helpers import requires_catalog
from twiggy_genie.app import create_app

pytestmark = requires_catalog


@pytest.mark.parametrize("persistent", [False, True], ids=["in-memory", "postgresql"])
def test_verified_accounts_reopen_only_their_own_saved_profiles(monkeypatch, persistent):
    if persistent:
        database_url = environ.get("TWIGGY_TEST_DATABASE_URL")
        if not database_url:
            pytest.skip("Set TWIGGY_TEST_DATABASE_URL to run with PostgreSQL.")
        monkeypatch.setenv("TWIGGY_DATABASE_URL", database_url)
    alice, bob = str(uuid4()), str(uuid4())
    credentials = {"alice-first": alice, "alice-new": alice, "bob": bob}
    profiles = {}

    def supabase(request):
        token = request.headers["Authorization"].removeprefix("Bearer ")
        owner = credentials.get(token)
        if request.url.path == "/auth/v1/user":
            return httpx.Response(200, json={"id": owner}) if owner else httpx.Response(401)
        assert request.url.path == "/rest/v1/customer_profiles"
        assert owner is not None
        if request.method == "POST":
            row = json.loads(request.content)
            assert row["user_id"] == owner
            profiles[owner] = row
            return httpx.Response(201, json=[row])
        assert request.url.params["user_id"] == f"eq.{owner}"
        return httpx.Response(200, json=[profiles[owner]] if owner in profiles else [])

    transport = httpx.MockTransport(supabase)
    monkeypatch.setenv("SUPABASE_URL", "https://test.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test")
    profile = {
        "city": "Pune",
        "address": "Shaniwar Wada, Pune",
        "diet": "veg",
        "allergens": ["peanut"],
        "budget": 250,
    }
    with TestClient(create_app(supabase_transport=transport)) as client:
        assert (
            client.get("/api/profile", headers={"Authorization": "Bearer forged"}).status_code
            == 401
        )
        alice_headers = {"Authorization": "Bearer alice-first"}
        assert client.put("/api/profile", headers=alice_headers, json=profile).status_code == 200
        bob_headers = {"Authorization": "Bearer bob"}
        bob_profile = client.get("/api/profile", headers=bob_headers)
        assert bob_profile.status_code == 200
        assert bob_profile.json() is None
        assert (
            client.put(
                "/api/profile", headers=bob_headers, json={**profile, "budget": 400}
            ).status_code
            == 200
        )

        added = client.post("/api/cart/items", headers=alice_headers, json={"dish_id": "D0562"})
        assert added.status_code == 200
        assert client.get("/api/cart", headers=bob_headers).json()["items"] == []
        limit = client.patch(
            "/api/checkout/settings", headers=alice_headers,
            json={"order_limit": 250, "approved_budget": 350},
        )
        assert limit.status_code == 200
        assert limit.json()["approved_budget"] == 350
        previous = client.post("/api/orders/preview", headers=alice_headers).json()
        assert previous["summary"]["destination"] == profile["address"]

        profile = {**profile, "address": "FC Road, Pune"}
        assert client.put("/api/profile", headers=alice_headers, json=profile).status_code == 200
        stale = client.post(
            "/api/orders",
            headers=alice_headers,
            json={
                "confirmation_id": previous["confirmation_id"],
            },
        )
        assert stale.json()["detail"]["code"] == "stale_preview"
        assert client.get("/api/cart", headers=alice_headers).json() == added.json()
        assert client.get("/api/orders", headers=alice_headers).json() == []
        new_preview = client.post("/api/orders/preview", headers=alice_headers).json()
        assert new_preview["summary"]["destination"] == profile["address"]
        assert new_preview["summary"]["order_limit"] == 250
        second = client.get("/api/cart/status", headers=alice_headers).json()
        assert second["checkout_revision"] > previous["summary"]["checkout_revision"]
        assert second["checkout"]["destination"] == profile["address"]
        assert second["checkout"]["approved_budget"] is None

        other_address = {**profile, "address": "Shaniwar Wada, Pune"}
        assert (
            client.put("/api/profile", headers=alice_headers, json=other_address).status_code == 200
        )
        assert client.put("/api/profile", headers=alice_headers, json=profile).status_code == 200
        old_details = {"confirmation_id": new_preview["confirmation_id"]}
        stale_round_trip = client.post("/api/orders", headers=alice_headers, json=old_details)
        assert stale_round_trip.json()["detail"]["code"] == "stale_preview"
        assert client.get("/api/orders", headers=alice_headers).json() == []

        fresh = client.post("/api/orders/preview", headers=alice_headers).json()
        approval = {"confirmation_id": fresh["confirmation_id"]}
        placed = client.post("/api/orders", headers=alice_headers, json=approval).json()["result"]
        retried = client.post("/api/orders", headers=alice_headers, json=approval)
        assert retried.json()["detail"]["code"] == "confirmation_used"
        orders = client.get("/api/orders", headers=alice_headers).json()
        assert [order["order_id"] for order in orders] == [placed["order_id"]]
        assert placed["summary"]["destination"] == profile["address"]
        assert client.get("/api/cart", headers=alice_headers).json()["items"] == []

    with TestClient(create_app(supabase_transport=transport)) as client:
        response = client.get("/api/profile", headers={"Authorization": "Bearer alice-new"})
        assert response.status_code == 200
        assert response.json() == {**profile, "coordinates": None}
