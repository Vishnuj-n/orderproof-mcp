from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

from psycopg.types.json import Jsonb

from twiggy_genie.chat import ChatController, ChatReview, Conversation, SwapChoice
from twiggy_genie.chat_intent import TurnConstraints
from twiggy_genie.chat_state import (
    ChatSessionStore,
    record_session_turn,
    unwrap_session_envelope,
)
from twiggy_genie.commerce import CartEdit, CartItem, CheckoutChallenge, OrderSummary


def _make_review(expires_at: datetime) -> ChatReview:
    summary = OrderSummary(
        restaurant_id="R001",
        cart_revision=2,
        checkout_revision=1,
        items=(CartItem(dish_id="DISH-1", name="Paneer Tikka", unit_price=240, quantity=1),),
        total=240,
        destination="Indiranagar",
        eta_minutes=30,
        approved_budget=300,
        order_limit=500,
    )
    return ChatReview(
        review_id="rev-123",
        stage="preview",
        expires_at=expires_at,
        summary=summary,
        requires_additional_approval=False,
    )


def _make_challenge(confirmation_id: str) -> CheckoutChallenge:
    return CheckoutChallenge(
        confirmation_id=confirmation_id,
        expires_at=datetime(2026, 12, 31, 12, 0, tzinfo=UTC),
        summary=_make_review(datetime(2026, 12, 31, 12, 0, tzinfo=UTC)).summary,
    )


def test_round_trip_serialization_and_restore() -> None:
    now = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    review = _make_review(now + timedelta(minutes=15))
    challenge = _make_challenge("secret-confirmation-token-999")

    conversation = Conversation(
        pending=(review, challenge),
        previous={"role": "user", "content": "under 400"},
        reply={"role": "assistant", "content": "Here are options."},
        history=[{"role": "user", "content": f"msg-{i}"} for i in range(8)],
        cap=400,
        choice=(TurnConstraints(cap=400, eta=30, quantity=2), {"DISH-1": "Paneer Tikka"}),
        choice_prices={"DISH-1": 240},
        swap=SwapChoice(
            revision=2,
            edit=CartEdit(dish_id="DISH-1", quantity=1, replacement_dish_id="DISH-2"),
        ),
        avoid={"peanuts", "shellfish"},
    )

    serialized = ChatSessionStore.serialize(conversation)
    assert len(serialized["history"]) == 6
    assert serialized["history"][0]["content"] == "msg-2"
    assert serialized["avoid"] == ["peanuts", "shellfish"]
    assert serialized["cap"] == 400
    assert serialized["choice_prices"] == {"DISH-1": 240}
    assert serialized["choice_constraints"] == {"cap": 400, "eta": 30, "quantity": 2}
    assert serialized["choice_map"] == {"DISH-1": "Paneer Tikka"}
    assert serialized["swap_revision"] == 2
    assert serialized["swap_edit"] == {
        "dish_id": "DISH-1",
        "quantity": 1,
        "replacement_dish_id": "DISH-2",
    }
    assert serialized["review"]["review_id"] == "rev-123"
    assert serialized["review"]["stage"] == "preview"

    restored = ChatSessionStore.restore(serialized, now=now)
    assert restored["avoid"] == {"peanuts", "shellfish"}
    assert len(restored["history"]) == 6
    assert restored["cap"] == 400
    assert restored["choice_prices"] == {"DISH-1": 240}
    assert restored["choice_constraints"] == {"cap": 400, "eta": 30, "quantity": 2}
    assert restored["choice_map"] == {"DISH-1": "Paneer Tikka"}
    assert restored["swap_revision"] == 2
    assert restored["swap_edit"] == {
        "dish_id": "DISH-1",
        "quantity": 1,
        "replacement_dish_id": "DISH-2",
    }
    assert restored["review"]["review_id"] == "rev-123"
    assert "pending" not in restored


def test_confirmation_id_is_never_serialized() -> None:
    secret = "conf-live-secret-do-not-persist"
    now = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    review = _make_review(now + timedelta(minutes=10))
    challenge = _make_challenge(secret)

    conversation = Conversation(pending=(review, challenge))
    serialized = ChatSessionStore.serialize(conversation)
    encoded = json.dumps(serialized)

    assert "confirmation_id" not in encoded
    assert secret not in encoded


def test_expired_review_is_dropped_on_restore() -> None:
    now = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    expired_review = _make_review(now - timedelta(seconds=1))
    conversation = Conversation(pending=(expired_review, _make_challenge("secret")))

    serialized = ChatSessionStore.serialize(conversation)
    assert serialized["review"] is not None

    restored = ChatSessionStore.restore(serialized, now=now)
    assert restored["review"] is None


def test_in_memory_store_load_and_save() -> None:
    store = ChatSessionStore(database=None)
    customer_id = uuid4()

    assert store.load_raw(customer_id) is None

    state = {"cap": 300, "avoid": ["dairy"], "history": []}
    store.save_raw(customer_id, state)

    loaded = store.load_raw(customer_id)
    assert loaded == state
    assert loaded is not state

    loaded["cap"] = 999
    assert store.load_raw(customer_id)["cap"] == 300

    store.delete(customer_id)
    assert store.load_raw(customer_id) is None


def test_postgres_store_skip_unchanged_jsonb_and_prune() -> None:
    cursor = MagicMock()
    cursor.fetchone.return_value = None
    cursor.rowcount = 3

    connection = MagicMock()
    connection.execute.return_value = cursor

    database = MagicMock()

    @contextmanager
    def fake_transaction():
        yield connection

    database.transaction = fake_transaction

    store = ChatSessionStore(database=database)
    customer_id = uuid4()

    assert store.load_raw(customer_id) is None
    assert connection.execute.call_count == 1
    assert "select state from twiggy_private.chat_sessions" in connection.execute.call_args[0][0]

    connection.execute.reset_mock()

    state = {"cap": 450, "avoid": ["nuts"], "history": []}
    store.save_raw(customer_id, state, previous=state.copy())
    connection.execute.assert_not_called()

    store.save_raw(customer_id, state, previous={"cap": 300})
    assert connection.execute.call_count == 2
    lock_sql, lock_params = connection.execute.call_args_list[0][0]
    assert "for update" in lock_sql
    assert lock_params == (customer_id,)
    sql, params = connection.execute.call_args_list[1][0]
    assert "insert into twiggy_private.chat_sessions" in sql
    assert params[0] == customer_id
    assert isinstance(params[1], Jsonb)
    assert params[1].obj == state

    connection.execute.reset_mock()

    deleted = store.prune_expired(timedelta(hours=12))
    assert deleted == 3
    assert connection.execute.call_count == 1
    prune_sql, prune_params = connection.execute.call_args[0]
    assert "delete from twiggy_private.chat_sessions" in prune_sql
    assert isinstance(prune_params[0], datetime)


def test_chat_controller_history_maps_roles_in_memory_and_from_db() -> None:
    customer_id = uuid4()
    controller = ChatController(mcp_url="http://localhost:8000/mcp", model_factory=MagicMock())

    empty = asyncio.run(controller.history(customer_id))
    assert empty.messages == []

    controller._conversations[customer_id] = Conversation(
        history=[
            {"role": "user", "content": "Show veg desserts"},
            {"role": "assistant", "content": "Here are two options."},
            {"role": "system", "content": "ignored"},
            {"role": "assistant", "content": "   "},
        ]
    )
    loaded = asyncio.run(controller.history(customer_id))
    assert [(m.role, m.text) for m in loaded.messages] == [
        ("customer", "Show veg desserts"),
        ("genie", "Here are two options."),
    ]

    persisted_state = {
        "history": [
            {"role": "user", "content": "Add gulab jamun"},
            {"role": "assistant", "content": "Added to your cart."},
        ],
        "avoid": [],
        "choice_prices": {},
        "choice_options": [],
    }
    cursor = MagicMock()
    cursor.fetchone.return_value = (persisted_state,)
    connection = MagicMock()
    connection.execute.return_value = cursor
    database = MagicMock()

    @contextmanager
    def fake_transaction():
        yield connection

    database.transaction = fake_transaction

    db_controller = ChatController(
        mcp_url="http://localhost:8000/mcp",
        model_factory=MagicMock(),
        database=database,
    )
    db_loaded = asyncio.run(db_controller.history(customer_id))
    assert [(m.role, m.text) for m in db_loaded.messages] == [
        ("customer", "Add gulab jamun"),
        ("genie", "Added to your cart."),
    ]

    asyncio.run(controller.reset(customer_id))
    assert asyncio.run(controller.history(customer_id)).messages == []

    connection.execute.reset_mock()
    db_controller._conversations[customer_id] = Conversation(
        history=[{"role": "user", "content": "Add gulab jamun"}]
    )
    asyncio.run(db_controller.reset(customer_id))
    assert customer_id not in db_controller._conversations
    assert connection.execute.call_count == 1
    delete_sql, delete_params = connection.execute.call_args[0]
    assert "delete from twiggy_private.chat_sessions where customer_id = %s" in delete_sql
    assert delete_params == (customer_id,)


def test_multi_session_upgrade_create_select_delete() -> None:
    customer_id = uuid4()
    controller = ChatController(mcp_url="http://localhost:8000/mcp", model_factory=MagicMock())

    legacy_v1 = {
        "history": [
            {"role": "user", "content": "buy fruit custard from desi cafe"},
            {"role": "assistant", "content": "Which variant would you like?"},
        ],
        "avoid": ["dairy"],
        "choice_prices": {},
        "choice_options": [],
    }
    controller._sessions.save_raw(customer_id, legacy_v1)

    upgraded = asyncio.run(controller.history(customer_id))
    assert upgraded.session_id == "legacy"
    assert len(upgraded.sessions) == 1
    assert upgraded.sessions[0].title == "buy fruit custard from desi cafe"
    assert upgraded.sessions[0].message_count == 2
    assert [(m.role, m.text) for m in upgraded.messages] == [
        ("customer", "buy fruit custard from desi cafe"),
        ("genie", "Which variant would you like?"),
    ]

    started = asyncio.run(controller.new_session(customer_id))
    assert started.messages == []
    assert started.session_id != "legacy"
    assert len(started.sessions) == 1

    raw, envelope = asyncio.run(controller._load_envelope(customer_id))
    record_session_turn(
        envelope,
        started.session_id,
        "Order masala dosa",
        "Added Masala Dosa.",
        ChatSessionStore.serialize(Conversation(cap=250)),
    )
    asyncio.run(controller._save_envelope(customer_id, envelope, previous=raw))

    listed = asyncio.run(controller.list_sessions(customer_id))
    assert len(listed.sessions) == 2
    assert listed.active_session_id == started.session_id

    switched = asyncio.run(controller.select_session(customer_id, "legacy"))
    assert switched.session_id == "legacy"
    assert switched.messages[0].text == "buy fruit custard from desi cafe"
    assert controller._conversations[customer_id].avoid == {"dairy"}

    after_delete = asyncio.run(controller.delete_session(customer_id, "legacy"))
    assert len(after_delete.sessions) == 1
    assert after_delete.session_id == started.session_id
    assert after_delete.messages[0].text == "Order masala dosa"

    empty_env = unwrap_session_envelope(None)
    assert empty_env == {"version": 2, "active_session_id": None, "sessions": []}


def test_save_raw_merges_concurrent_session_updates() -> None:
    store = ChatSessionStore(database=None)
    customer_id = uuid4()

    base = {
        "version": 2,
        "active_session_id": "s1",
        "sessions": [
            {"id": "s1", "title": "First", "updated_at": "2026-01-01T00:00:00+00:00", "messages": []},
            {"id": "s2", "title": "Second", "updated_at": "2026-01-01T00:00:00+00:00", "messages": []},
        ],
    }
    store.save_raw(customer_id, base)

    # Worker A updates s1 while Worker B adds s3 and updates s2.
    worker_a = {
        "version": 2,
        "active_session_id": "s1",
        "sessions": [
            {
                "id": "s1",
                "title": "First",
                "updated_at": "2026-01-01T00:01:00+00:00",
                "messages": [{"role": "customer", "text": "hello from A"}],
            },
            {"id": "s2", "title": "Second", "updated_at": "2026-01-01T00:00:00+00:00", "messages": []},
        ],
    }
    worker_b = {
        "version": 2,
        "active_session_id": "s3",
        "sessions": [
            {"id": "s1", "title": "First", "updated_at": "2026-01-01T00:00:00+00:00", "messages": []},
            {
                "id": "s2",
                "title": "Second",
                "updated_at": "2026-01-01T00:02:00+00:00",
                "messages": [{"role": "customer", "text": "hello from B"}],
            },
            {"id": "s3", "title": "Third", "updated_at": "2026-01-01T00:02:00+00:00", "messages": []},
        ],
    }

    store.save_raw(customer_id, worker_a, previous=base)
    store.save_raw(customer_id, worker_b, previous=base)

    merged = store.load_raw(customer_id)
    assert merged is not None
    by_id = {entry["id"]: entry for entry in merged["sessions"]}
    assert set(by_id) == {"s1", "s2", "s3"}
    assert by_id["s1"]["messages"] == [{"role": "customer", "text": "hello from A"}]
    assert by_id["s2"]["messages"] == [{"role": "customer", "text": "hello from B"}]
    assert merged["active_session_id"] == "s3"
