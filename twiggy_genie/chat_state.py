from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from twiggy_genie.database import Database

MAX_HISTORY_ENTRIES = 6
_REVIEW_METADATA_FIELDS = frozenset(
    {"review_id", "stage", "expires_at", "summary", "requires_additional_approval"}
)


class PersistedConversation(BaseModel):
    history: list[dict[str, Any]] = Field(default_factory=list)
    previous: dict[str, Any] | None = None
    reply: dict[str, Any] | None = None
    cap: int | None = None
    choice_constraints: dict[str, Any] | None = None
    choice_map: dict[str, str] | None = None
    choice_prices: dict[str, int] = Field(default_factory=dict)
    choice_options: list[dict[str, Any]] = Field(default_factory=list)
    swap_revision: int | None = None
    swap_edit: dict[str, Any] | None = None
    avoid: list[str] = Field(default_factory=list)
    review: dict[str, Any] | None = None


def _to_json_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return deepcopy(value)
    return dict(value)


def _sanitize_review(review: Any) -> dict[str, Any] | None:
    raw = _to_json_dict(review)
    if raw is None:
        return None
    return {key: value for key, value in raw.items() if key in _REVIEW_METADATA_FIELDS}


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        normalized = value.replace("Z", "+00:00") if value.endswith("Z") else value
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


class ChatSessionStore:
    def __init__(self, database: Database | None = None) -> None:
        self._database = database
        self._memory: dict[UUID, dict[str, Any]] = {}

    @staticmethod
    def serialize(conversation: Any) -> dict[str, Any]:
        history_raw = getattr(conversation, "history", ()) or ()
        history = [
            item
            for entry in list(history_raw)[-MAX_HISTORY_ENTRIES:]
            if (item := _to_json_dict(entry)) is not None
        ]

        choice_constraints: dict[str, Any] | None = None
        choice_map: dict[str, str] | None = None
        choice = getattr(conversation, "choice", None)
        if choice is not None:
            constraints, offered = choice
            choice_constraints = {
                "cap": constraints.cap,
                "eta": constraints.eta,
                "quantity": constraints.quantity,
            }
            choice_map = dict(offered)

        swap_revision: int | None = None
        swap_edit: dict[str, Any] | None = None
        swap = getattr(conversation, "swap", None)
        if swap is not None:
            swap_revision = swap.revision
            swap_edit = _to_json_dict(swap.edit)

        pending = getattr(conversation, "pending", None)
        review_data = _sanitize_review(pending[0]) if pending is not None else None

        avoid = sorted(getattr(conversation, "avoid", ()) or ())
        choice_prices = dict(getattr(conversation, "choice_prices", {}) or {})
        choice_options = [
            deepcopy(item)
            for item in (getattr(conversation, "choice_options", ()) or ())
            if isinstance(item, dict)
        ]

        snapshot = PersistedConversation(
            history=history,
            previous=_to_json_dict(getattr(conversation, "previous", None)),
            reply=_to_json_dict(getattr(conversation, "reply", None)),
            cap=getattr(conversation, "cap", None),
            choice_constraints=choice_constraints,
            choice_map=choice_map,
            choice_prices=choice_prices,
            choice_options=choice_options,
            swap_revision=swap_revision,
            swap_edit=swap_edit,
            avoid=avoid,
            review=review_data,
        )
        return snapshot.model_dump(mode="json")

    @staticmethod
    def restore(data: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
        snapshot = PersistedConversation.model_validate(data)
        reference_now = now if now is not None else datetime.now(UTC)
        if reference_now.tzinfo is None:
            reference_now = reference_now.replace(tzinfo=UTC)

        review = _sanitize_review(snapshot.review)
        if review is not None:
            expires_at = _parse_datetime(review.get("expires_at"))
            if expires_at is None or expires_at <= reference_now:
                review = None

        return {
            "history": [deepcopy(entry) for entry in snapshot.history[-MAX_HISTORY_ENTRIES:]],
            "previous": deepcopy(snapshot.previous),
            "reply": deepcopy(snapshot.reply),
            "cap": snapshot.cap,
            "choice_constraints": deepcopy(snapshot.choice_constraints),
            "choice_map": deepcopy(snapshot.choice_map),
            "choice_prices": dict(snapshot.choice_prices),
            "choice_options": [deepcopy(item) for item in snapshot.choice_options],
            "swap_revision": snapshot.swap_revision,
            "swap_edit": deepcopy(snapshot.swap_edit),
            "avoid": set(snapshot.avoid),
            "review": review,
        }

    def load_raw(self, customer_id: UUID) -> dict[str, Any] | None:
        if self._database is None:
            stored = self._memory.get(customer_id)
            return deepcopy(stored) if stored is not None else None
        with self._database.transaction() as connection:
            row = connection.execute(
                "select state from twiggy_private.chat_sessions where customer_id = %s",
                (customer_id,),
            ).fetchone()
            return deepcopy(row[0]) if row is not None else None

    def save_raw(
        self,
        customer_id: UUID,
        state: dict[str, Any],
        *,
        previous: dict[str, Any] | None = None,
    ) -> None:
        if previous is not None and state == previous:
            return
        if self._database is None:
            self._memory[customer_id] = deepcopy(state)
            return
        with self._database.transaction() as connection:
            connection.execute(
                """
                insert into twiggy_private.chat_sessions (customer_id, state, updated_at)
                values (%s, %s, now())
                on conflict (customer_id)
                do update set state = excluded.state, updated_at = excluded.updated_at
                """,
                (customer_id, Jsonb(state)),
            )

    def prune_expired(self, max_age: timedelta = timedelta(hours=24)) -> int:
        if self._database is None:
            return 0
        cutoff = datetime.now(UTC) - max_age
        with self._database.transaction() as connection:
            cursor = connection.execute(
                "delete from twiggy_private.chat_sessions where updated_at < %s",
                (cutoff,),
            )
            return max(cursor.rowcount, 0)
