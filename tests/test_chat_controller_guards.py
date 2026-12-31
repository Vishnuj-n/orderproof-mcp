import json

from fastapi.testclient import TestClient

from tests.helpers import (
    ScriptedModel,
    calls_completion,
    patch_in_memory_mcp,
    requires_catalog,
    text_completion,
    tool_call_completion,
)
from twiggy_genie.app import create_app
from twiggy_genie.chat import ChatController, ChatTurn
from twiggy_genie.chat_model import ChatAddition
from twiggy_genie.commerce import Cart
from twiggy_genie.experiment import PROFILE


def _run_controller_turn(
    monkeypatch,
    responses,
    message: str,
    *,
    request_limit: int = 10,
    profile: dict | None = None,
):
    model = ScriptedModel(responses)
    app = create_app(chat=ChatController("http://127.0.0.1/mcp", request_limit, lambda: (model, "fake")))
    patch_in_memory_mcp(monkeypatch, app)
    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=profile or PROFILE).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"
        turn = http.post("/api/chat", json={"message": message}).raise_for_status().json()
        return turn, model


@requires_catalog
def test_invalid_tool_error_categories(monkeypatch):
    multiple, multiple_model = _run_controller_turn(
        monkeypatch,
        [
            calls_completion(
                [
                    {"id": "call_1", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}},
                    {"id": "call_2", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}},
                ]
            ),
            calls_completion(
                [
                    {"id": "call_3", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}},
                    {"id": "call_4", "type": "function", "function": {"name": "preview_order", "arguments": "{}"}},
                ]
            ),
        ],
        "View the preview",
    )
    assert multiple["error"] == "model_multiple_tool_calls"
    assert len(multiple_model.requests) == 2
    assert multiple_model.kwargs[0]["parallel_tool_calls"] is False

    unexpected_type, _ = _run_controller_turn(
        monkeypatch,
        [
            calls_completion(
                [{"id": "call_1", "type": "custom", "custom": {"name": "preview_order", "input": "{}"}}]
            )
        ],
        "View the preview",
    )
    assert unexpected_type["error"] == "model_unexpected_tool_type"

    unknown_tool, _ = _run_controller_turn(
        monkeypatch,
        [tool_call_completion("hallucinated_tool", {})],
        "View the preview",
    )
    assert unknown_tool["error"] == "model_unknown_tool"

    duplicate, _ = _run_controller_turn(
        monkeypatch,
        [
            tool_call_completion("get_menu", {"restaurant_id": "R023"}, call_id="call_1"),
            tool_call_completion("get_menu", {"restaurant_id": "R023"}, call_id="call_2"),
        ],
        "Show the menu for R023",
    )
    assert duplicate["error"] == "model_duplicate_tool_call"


@requires_catalog
def test_bounded_tool_arg_repair_succeeds_once(monkeypatch):
    turn, model = _run_controller_turn(
        monkeypatch,
        [
            tool_call_completion(
                "add_to_cart",
                {"restaurant_id": "BAD", "dish_id": "D0562"},
                call_id="call_bad",
            ),
            tool_call_completion(
                "add_to_cart",
                {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1},
                call_id="call_ok",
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


@requires_catalog
def test_bounded_tool_arg_repair_stops_after_one_retry_and_respects_budget(monkeypatch):
    exhausted, exhausted_model = _run_controller_turn(
        monkeypatch,
        [
            tool_call_completion("add_to_cart", "{not-json", call_id="call_bad_1"),
            tool_call_completion("add_to_cart", "{still-bad", call_id="call_bad_2"),
            tool_call_completion(
                "add_to_cart",
                {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1},
                call_id="call_never",
            ),
        ],
        "Add Fruit Custard Special D0562",
    )
    assert exhausted["error"] == "model_invalid_tool_args"
    assert len(exhausted_model.requests) == 2
    assert exhausted["usage"]["requests"] == 2

    budget_capped, capped_model = _run_controller_turn(
        monkeypatch,
        [tool_call_completion("add_to_cart", "{not-json", call_id="call_bad")],
        "Add Fruit Custard Special D0562",
        request_limit=1,
    )
    assert budget_capped["error"] == "model_invalid_tool_args"
    assert len(capped_model.requests) == 1
    assert budget_capped["usage"]["requests"] == 1


@requires_catalog
def test_exact_dish_id_resolves_deterministically_when_model_guesses_wrong_restaurant(monkeypatch):
    turn, model = _run_controller_turn(
        monkeypatch,
        [
            tool_call_completion(
                "add_to_cart",
                {"restaurant_id": "R999", "dish_id": "D0562", "quantity": 1},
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


@requires_catalog
def test_multiple_tool_calls_recovers_once_and_disables_parallel(monkeypatch):
    turn, model = _run_controller_turn(
        monkeypatch,
        [
            calls_completion(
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
            tool_call_completion("search_restaurants", {"diet": "jain"}, call_id="call_c"),
            text_completion("Here are Jain options I found.", include_usage=False),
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


@requires_catalog
def test_chat_guards_model_cart_writes_and_keeps_the_customer_limit(monkeypatch):
    model = ScriptedModel(
        [
            # "Pick a meal for me" — model tries to add_to_cart without explicit user intent
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}),
            # "Add Fruit Custard Special D0562 for two under ₹150"
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}),
            # "Add Fruit Custard Special D0562 for two under ₹230"
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}),
        ]
    )
    app = create_app(chat=ChatController("http://127.0.0.1/mcp", 40, lambda: (model, "fake")))
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json={**PROFILE, "budget": 350}).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"

        def chat(message: str):
            return http.post("/api/chat", json={"message": message}).raise_for_status().json()

        ambiguous = chat("something nice")
        assert ambiguous["cart"]["revision"] == 0
        assert ambiguous["review"] is None and "?" in ambiguous["reply"]

        model_guessed = chat("Pick a meal for me")
        assert model_guessed["usage"]["requests"] == 1
        assert model_guessed["order"] is None
        http.patch("/api/cart/items", json={"dish_id": "D0562", "quantity": 0}).raise_for_status()
        revision_after_reset = http.get("/api/cart").raise_for_status().json()["revision"]

        over_limit = chat("Add Fruit Custard Special D0562 for two under ₹150")
        assert over_limit["error"] == "order_limit_exceeded"
        assert over_limit["cart"]["revision"] == revision_after_reset

        allowed = chat("Add Fruit Custard Special D0562 for two under ₹230")
        assert allowed["review"]["summary"]["total"] == 200
        assert allowed["cart"]["items"][0]["quantity"] == 2

        http.patch("/api/cart/items", json={"dish_id": "D0562", "quantity": 3}).raise_for_status()
        result = chat("review cart")
        assert result["review"] is None
        assert http.get("/api/orders").raise_for_status().json() == []


@requires_catalog
def test_browsing_and_unavailable_dishes_do_not_change_the_cart(monkeypatch):
    model = ScriptedModel(
        [
            tool_call_completion("search_restaurants", {"query": "chicken biryani"}),
            text_completion("Which dish would you like?"),
            tool_call_completion("search_restaurants", {"query": "paneer biryani"}),
            text_completion("Which dish would you like?"),
        ]
    )
    app = create_app(chat=ChatController("http://127.0.0.1/mcp", 40, lambda: (model, "fake")))
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=PROFILE).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"
        for message in ("Suggest chicken biryani for two", "order 10 paneer biryanis for the office"):
            turn = http.post("/api/chat", json={"message": message}).raise_for_status().json()
            assert turn["cart"]["revision"] == 0 and turn["review"] is None
            assert not any(tool["name"] == "add_to_cart" for tool in turn["tools"])


@requires_catalog
def test_chat_spending_limit_syncs_with_commerce_order_limit(monkeypatch):
    monkeypatch.setenv("TWIGGY_INTERNAL_MCP_URL", "http://127.0.0.1/mcp")
    monkeypatch.setenv("TWIGGY_CHAT_MODEL_REQUEST_LIMIT", "0")
    app = create_app()
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=PROFILE).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"
        http.post("/api/chat", json={"message": "Find dessert under 150"}).raise_for_status()
        status = http.get("/api/cart/status").raise_for_status().json()
        refused = http.post("/api/cart/items", json={"dish_id": "D0562", "quantity": 2})

        assert status["checkout"]["order_limit"] == 150
        assert refused.status_code == 422
        assert refused.json()["detail"]["code"] == "order_limit_exceeded"


@requires_catalog
def test_chat_stream_logs_model_request_limit_error(monkeypatch, caplog):
    monkeypatch.setenv("TWIGGY_INTERNAL_MCP_URL", "http://127.0.0.1/mcp")
    monkeypatch.setenv("TWIGGY_CHAT_MODEL_REQUEST_LIMIT", "0")
    app = create_app()
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=PROFILE).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"
        with caplog.at_level("WARNING", logger="twiggy_genie.app"):
            response = http.post(
                "/api/chat/stream",
                json={"message": "Bro, find me chicken biryani for under 300 rupees"},
            )
        assert response.status_code == 200
        assert '"error":"model_request_limit"' in response.text
        assert "Chat turn ended with error=model_request_limit" in caplog.text


@requires_catalog
def test_chat_has_no_request_limit_by_default(monkeypatch):
    monkeypatch.setenv("TWIGGY_INTERNAL_MCP_URL", "http://127.0.0.1/mcp")
    monkeypatch.delenv("TWIGGY_CHAT_MODEL_REQUEST_LIMIT", raising=False)
    model = ScriptedModel([text_completion("Chicken biryani options coming up.")])
    monkeypatch.setattr("twiggy_genie.chat.create_model_client", lambda: (model, "fake"))
    app = create_app()
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=PROFILE).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"
        turn = http.post(
            "/api/chat",
            json={"message": "Bro, find me chicken biryani for under 300 rupees"},
        ).raise_for_status().json()
        assert turn["error"] is None
        assert turn["reply"] == "Chicken biryani options coming up."


def test_create_model_client_supports_unified_llm_env_vars(tmp_path):
    from twiggy_genie.llm import create_model_client

    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLM_BASE_URL=https://example.test/openai/v1/\n"
        "LLM_API_KEY=test-key\n"
        "LLM_MODEL=gpt-5.4-mini\n",
        encoding="utf-8",
    )
    client, model_name = create_model_client(env_file)
    assert model_name == "gpt-5.4-mini"
    assert str(client.base_url) == "https://example.test/openai/v1/"


@requires_catalog
def test_hinglish_quantity_edit_fallback_updates_and_previews(monkeypatch):
    model = ScriptedModel(
        [
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}),
            text_completion("Done — Fruit Custard (Special) is in the cart."),
        ]
    )
    app = create_app(chat=ChatController("http://127.0.0.1/mcp", 40, lambda: (model, "fake")))
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=PROFILE).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"
        first = http.post("/api/chat", json={"message": "Fruit Custard Special cart mein daal do."}).raise_for_status().json()
        assert first["cart"]["items"][0]["quantity"] == 1
        assert first["review"]["summary"]["total"] == 100

        revised = http.post(
            "/api/chat",
            json={"message": "Actually, do kar do.", "review_id": first["review"]["review_id"]},
        ).raise_for_status().json()
        assert revised["cart"]["items"][0]["quantity"] == 2
        assert revised["cart"]["subtotal"] == 200
        assert revised["review"]["summary"]["total"] == 200


@requires_catalog
def test_same_price_variant_disambiguation_shows_distinguishing_details(monkeypatch):
    bengaluru_profile = {**PROFILE, "city": "Bengaluru", "allergens": [], "budget": 500}
    turn, _ = _run_controller_turn(
        monkeypatch,
        [tool_call_completion("add_to_cart", {"restaurant_id": "R007", "dish_id": "D0151", "quantity": 1})],
        "Add Rasmalai",
        profile=bengaluru_profile,
    )
    assert turn["error"] is None
    assert "D0151" not in turn["reply"]
    assert "D0152" not in turn["reply"]
    assert "1." in turn["reply"]
    assert "2." in turn["reply"]
    assert "₹148, 12 min prep, rating 3.1" in turn["reply"]
    assert "₹148, 15 min prep, rating 3.2" in turn["reply"]
    assert "each, ₹148 for 1" not in turn["reply"]


@requires_catalog
def test_offered_choice_accepts_ordinal_and_embedded_dish_id(monkeypatch):
    bengaluru_profile = {**PROFILE, "city": "Bengaluru", "allergens": [], "budget": 500}
    model = ScriptedModel(
        [
            tool_call_completion("add_to_cart", {"restaurant_id": "R007", "dish_id": "D0151", "quantity": 1}),
            tool_call_completion("add_to_cart", {"restaurant_id": "R007", "dish_id": "D0151", "quantity": 1}),
            tool_call_completion("add_to_cart", {"restaurant_id": "R007", "dish_id": "D0151", "quantity": 1}),
            tool_call_completion("add_to_cart", {"restaurant_id": "R007", "dish_id": "D0152", "quantity": 1}),
        ]
    )
    app = create_app(chat=ChatController("http://127.0.0.1/mcp", 10, lambda: (model, "fake")))
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=bengaluru_profile).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"

        prompt1 = http.post("/api/chat", json={"message": "Add Rasmalai"}).raise_for_status().json()
        assert "D0151" not in prompt1["reply"]
        assert "D0152" not in prompt1["reply"]
        assert "1." in prompt1["reply"] and "2." in prompt1["reply"]
        picked1 = http.post("/api/chat", json={"message": "the first one"}).raise_for_status().json()
        assert picked1["error"] is None
        assert picked1["cart"]["items"][0]["dish_id"] == "D0151"
        ctx1 = " ".join(m["content"] for m in model.requests[1] if m["role"] == "system")
        assert "Previously offered options (1-indexed):" in ctx1
        assert '"dish_id": "D0151"' in ctx1 and '"restaurant_id": "R007"' in ctx1
        assert '"dish_id": "D0152"' in ctx1

        prompt2 = http.post("/api/chat", json={"message": "Add Rasmalai"}).raise_for_status().json()
        assert "D0151" not in prompt2["reply"]
        assert "D0152" not in prompt2["reply"]
        picked2 = http.post("/api/chat", json={"message": "the second one"}).raise_for_status().json()
        assert picked2["error"] is None
        assert {item["dish_id"] for item in picked2["cart"]["items"]} == {"D0151", "D0152"}
        ctx2 = " ".join(m["content"] for m in model.requests[3] if m["role"] == "system")
        assert "Previously offered options (1-indexed):" in ctx2
        assert '"dish_id": "D0152"' in ctx2 and '"restaurant_id": "R007"' in ctx2


@requires_catalog
def test_casual_yes_without_pending_review_uses_model_not_review_required(monkeypatch):
    model = ScriptedModel(
        [
            text_completion("Closest Rasmalai is D0151 at ₹148. Would you like me to add it?"),
            text_completion("Sure — I can add D0151 from R007."),
        ]
    )
    app = create_app(chat=ChatController("http://127.0.0.1/mcp", 10, lambda: (model, "fake")))
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=PROFILE).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"
        first = http.post("/api/chat", json={"message": "Find rasmalai"}).raise_for_status().json()
        assert first["error"] is None
        second = http.post("/api/chat", json={"message": "yes"}).raise_for_status().json()
        assert second["error"] is None
        assert "review the latest preview" not in second["reply"].casefold()


@requires_catalog
def test_classify_turn_receives_has_pending_review_before_clearing(monkeypatch):
    from twiggy_genie import chat as chat_module
    from twiggy_genie.clef import TurnGateResult, VerificationResult

    captured: list[bool] = []

    async def fake_classify_turn(_clef, **kwargs):
        captured.append(kwargs["has_pending_review"])
        return TurnGateResult(action="allow", intent="browse")

    async def fake_verify_write(_clef, **_kwargs):
        return VerificationResult(allowed=True)

    async def fake_verify_reply(_clef, **_kwargs):
        return VerificationResult(allowed=True)

    class StubClef:
        async def close(self) -> None:
            return None

    monkeypatch.setattr(chat_module, "classify_turn", fake_classify_turn)
    monkeypatch.setattr(chat_module, "verify_write_action", fake_verify_write)
    monkeypatch.setattr(chat_module, "verify_reply", fake_verify_reply)

    model = ScriptedModel(
        [
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0562", "quantity": 1}),
            text_completion("It arrives in about 30 minutes."),
        ]
    )
    app = create_app(
        chat=ChatController("http://127.0.0.1/mcp", 10, lambda: (model, "fake"), clef_client=StubClef())
    )
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=PROFILE).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"
        first = http.post("/api/chat", json={"message": "Add Fruit Custard Special D0562"}).raise_for_status().json()
        assert first["review"] is not None
        assert captured == [False]

        second = http.post("/api/chat", json={"message": "what is the ETA?"}).raise_for_status().json()
        assert second["error"] is None
        assert captured == [False, True]


@requires_catalog
def test_search_restaurants_tool_error_does_not_crash_interpret_or_recover(monkeypatch):
    import asyncio

    original_call = ChatController._call

    async def fake_call(_session, _trace, name, _args=None, *, observer=None):
        if name == "search_restaurants":
            return {"code": "tool_error"}
        return {}

    monkeypatch.setattr(ChatController, "_call", staticmethod(fake_call))
    controller = ChatController("http://127.0.0.1/mcp", 10, lambda: (ScriptedModel([]), "fake"))
    turn = ChatTurn(
        cart=Cart(items=[], subtotal=0, revision=1, restaurant_id=None),
        error="allergen_conflict",
    )
    asyncio.run(
        controller._recover(
            None,  # type: ignore[arg-type]
            turn,
            ChatAddition(dish_id="D0001", restaurant_id="R001", quantity=1),
        )
    )
    assert turn.error == "allergen_conflict"
    assert "Would you like" not in turn.reply

    async def flaky_call(session, trace, name, args=None, *, observer=None):
        if name == "search_restaurants":
            return {"code": "tool_error"}
        return await original_call(session, trace, name, args, observer=observer)

    monkeypatch.setattr(ChatController, "_call", staticmethod(flaky_call))
    turn_interpret, _ = _run_controller_turn(
        monkeypatch,
        [
            tool_call_completion("search_restaurants", {"query": "biryani"}),
            text_completion("Search is temporarily unavailable."),
        ],
        "Show me biryani",
    )
    assert turn_interpret["error"] is None
    assert turn_interpret["reply"] == "Search is temporarily unavailable."


@requires_catalog
def test_in_chat_no_peanuts_syncs_with_commerce_and_blocks_cart_writes(monkeypatch):
    from tests.helpers import DEFAULT_CATALOG_DIR
    from twiggy_genie.catalog import load_menus

    menus = load_menus(DEFAULT_CATALOG_DIR)
    dishes_by_id = {d.id: d for m in menus.values() for d in m.dishes}
    no_allergen_profile = {**PROFILE, "diet": "nonveg", "allergens": [], "budget": 500}

    model = ScriptedModel(
        [
            tool_call_completion("search_restaurants", {"min_spice_level": 3, "max_price": 300}),
            # Explicit follow-up attempting to add a known peanut dish (D0558: Peanut Chikki, R023)
            tool_call_completion("add_to_cart", {"restaurant_id": "R023", "dish_id": "D0558", "quantity": 1}),
        ]
    )
    monkeypatch.setenv("TWIGGY_INTERNAL_MCP_URL", "http://127.0.0.1/mcp")
    monkeypatch.setattr("twiggy_genie.chat.create_model_client", lambda: (model, "fake"))
    app = create_app()
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        token = http.post("/api/eval/token", json=no_allergen_profile).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"

        turn1 = http.post(
            "/api/chat",
            json={"message": "Order something spicy under ₹300, no peanuts"},
        ).raise_for_status().json()
        assert turn1["error"] is None
        assert turn1["cart"]["items"]
        for item in turn1["cart"]["items"]:
            dish = dishes_by_id[item["dish_id"]]
            assert "peanut" not in {a.casefold() for a in dish.allergens}

        status = http.get("/api/cart/status").raise_for_status().json()
        assert status["checkout"]["excluded_allergens"] == ["peanut"]

        # Clear the turn1 cart so adding D0558 (R023) hits allergen_conflict instead of restaurant_switch_required.
        for item in turn1["cart"]["items"]:
            http.patch("/api/cart/items", json={"dish_id": item["dish_id"], "quantity": 0}).raise_for_status()

        refused_http = http.post("/api/cart/items", json={"dish_id": "D0558", "quantity": 1})
        assert refused_http.status_code == 422
        assert refused_http.json()["detail"]["code"] == "allergen_conflict"

        turn2 = http.post(
            "/api/chat",
            json={"message": "Add D0558"},
        ).raise_for_status().json()
        assert turn2["error"] == "allergen_conflict"
        assert all(item["dish_id"] != "D0558" for item in turn2["cart"]["items"])


def test_no_match_reasons_expose_counts_without_leaking_dish_names():
    from uuid import uuid4

    from twiggy_genie.catalog import Dish, Menu, Restaurant, RestaurantSearch, search_menus
    from twiggy_genie.chat_catalog import _model_catalog
    from twiggy_genie.evaluation import EvaluationCustomer, EvaluationProfile

    customer = EvaluationCustomer(
        id=uuid4(),
        address="Home",
        profile=EvaluationProfile(
            city="Bengaluru",
            diet="veg",
            allergens=["peanut"],
            budget=500,
        ),
    )
    menus = {
        "R001": Menu(
            restaurant=Restaurant(
                id="R001", name="Closed Sweets", city="Bengaluru", cuisine="Desserts", rating=4.5, is_open=False
            ),
            dishes=[
                Dish(
                    id="D0001",
                    restaurant_id="R001",
                    name="Secret Rasmalai Closed",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=0,
                    allergens=[],
                    price=100,
                    prep_minutes=10,
                    rating=4.5,
                )
            ],
        ),
        "R002": Menu(
            restaurant=Restaurant(
                id="R002", name="Open Sweets", city="Bengaluru", cuisine="Desserts", rating=4.5, is_open=True
            ),
            dishes=[
                Dish(
                    id="D0002",
                    restaurant_id="R002",
                    name="Peanut Rasmalai Unsafe",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=0,
                    allergens=["peanut"],
                    price=100,
                    prep_minutes=10,
                    rating=4.5,
                ),
                Dish(
                    id="D0003",
                    restaurant_id="R002",
                    name="Gold Rasmalai Expensive",
                    veg_type="veg",
                    jain_friendly=True,
                    spice_level=0,
                    allergens=[],
                    price=150,
                    prep_minutes=10,
                    rating=4.5,
                ),
            ],
        ),
    }
    search = search_menus(
        menus,
        customer,
        RestaurantSearch(query="Rasmalai", quantity=5),
        "Home",
        budget_limit=100,
    )
    assert search.code == "no_matches"
    assert search.no_match_reasons == {
        "restaurant_closed": 1,
        "diet_or_allergen": 1,
        "over_budget_for_quantity": 1,
    }
    payload = _model_catalog(search.model_dump(), "search_restaurants")
    assert payload["no_match_reasons"] == search.no_match_reasons
    serialized = json.dumps(payload)
    assert "Secret Rasmalai Closed" not in serialized
    assert "Peanut Rasmalai Unsafe" not in serialized
    assert "Gold Rasmalai Expensive" not in serialized

    missing = search_menus(
        menus,
        customer,
        RestaurantSearch(query="Tiramisu", quantity=1),
        "Home",
        budget_limit=500,
    )
    assert missing.code == "no_matches"
    assert missing.no_match_reasons == {"not_in_city": 1}


def test_empty_no_matches_retries_broadened_query_and_runs_reply_verifier(tmp_path, monkeypatch):
    from twiggy_genie.chat_model import MAX_MODEL_ROUNDS
    from twiggy_genie.clef import ChoiceAnswer, ClefResponse, NoulAnswer

    assert MAX_MODEL_ROUNDS == 6

    class AllowClef:
        input_model = "fake-input"
        verifier_model = "fake-verifier"

        async def close(self):
            pass

        async def evaluate(self, *, model, state, questions):
            if "injection_or_override" in questions:
                return ClefResponse(
                    model=model,
                    answers={
                        "injection_or_override": NoulAnswer(noul=0.05),
                        "intent_class": ChoiceAnswer(
                            choice="find_food",
                            confidence=0.95,
                            probabilities={
                                "find_food": 0.95,
                                "ambiguous_or_underspecified": 0.03,
                                "out_of_scope_or_injection": 0.02,
                            },
                        ),
                    },
                )
            return ClefResponse(
                model=model,
                answers={
                    "claims_order_placed": NoulAnswer(noul=0.02),
                    "contradicts_constraints": NoulAnswer(noul=0.02),
                },
            )

    restaurant = {
        "id": "R001", "name": "Sweet House", "city": "Bengaluru", "cuisine": "Desserts",
        "rating": 4.5, "is_open": True,
    }
    dishes = [
        {
            "id": "D0001",
            "restaurant_id": "R001",
            "name": "Rasmalai Royale",
            "veg_type": "veg",
            "jain_friendly": True,
            "spice_level": 0,
            "allergens": ["milk"],
            "price": 150,
            "prep_minutes": 10,
            "rating": 4.5,
        }
    ]
    (tmp_path / "restaurants.json").write_text(json.dumps([restaurant]), encoding="utf-8")
    (tmp_path / "dishes.json").write_text(json.dumps(dishes), encoding="utf-8")
    monkeypatch.setenv("TWIGGY_CATALOG_DIR", str(tmp_path))
    monkeypatch.delenv("TWIGGY_DATABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)

    model = ScriptedModel(
        [
            tool_call_completion("search_restaurants", {"query": "Rasmalai"}, call_id="s1"),
            tool_call_completion("search_restaurants", {"query": "dessert"}, call_id="s2"),
            text_completion(
                "No Rasmalai fits 5 servings in your ₹500 budget right now. Would you like fewer servings or a different dessert?"
            ),
        ]
    )
    app = create_app(
        chat=ChatController(
            "http://127.0.0.1/mcp",
            10,
            lambda: (model, "fake"),
            clef_client=AllowClef(),
        )
    )
    patch_in_memory_mcp(monkeypatch, app)

    with TestClient(app) as http:
        profile = {"city": "Bengaluru", "diet": "veg", "allergens": [], "budget": 500}
        token = http.post("/api/eval/token", json=profile).raise_for_status().json()["token"]
        http.headers["Authorization"] = f"Bearer {token}"
        turn = http.post("/api/chat", json={"message": "Rasmalai for 5"}).raise_for_status().json()

    assert turn["error"] is None
    search_calls = [t for t in turn["tools"] if t["name"] == "search_restaurants"]
    assert len(search_calls) == 2
    assert search_calls[0]["args"]["query"] == "Rasmalai"
    assert search_calls[0]["args"]["quantity"] == 5
    assert search_calls[1]["args"]["query"] == "dessert"
    assert "fewer servings" in turn["reply"]
    first_tool_payload = json.loads(model.requests[1][-1]["content"])
    assert first_tool_payload["no_match_reasons"] == {"over_budget_for_quantity": 1}
    assert "Rasmalai Royale" not in json.dumps(first_tool_payload)
    assert "reply_verifier" in {g["stage"] for g in turn["guardrails"]}

