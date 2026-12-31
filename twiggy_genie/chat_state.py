from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from twiggy_genie.database import Database

MAX_HISTORY_ENTRIES = 6
MAX_SAVED_SESSIONS = 30
MAX_SESSION_MESSAGES = 100
MAX_SESSION_TITLE_LEN = 48
_REVIEW_METADATA_FIELDS = frozenset(
    {"review_id", "stage", "expires_at", "summary", "requires_additional_approval"}
)


def summarize_session_title(messages: list[dict[str, Any]]) -> str:
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("role") in {"customer", "user"}:
            raw = message.get("text") if "text" in message else message.get("content")
            if isinstance(raw, str):
                compact = " ".join(raw.split())
                if compact:
                    if len(compact) > MAX_SESSION_TITLE_LEN:
                        return compact[: MAX_SESSION_TITLE_LEN - 1].rstrip() + "…"
                    return compact
    return "New chat"


def messages_from_llm_history(history: list[Any]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    for entry in history:
        if not isinstance(entry, dict):
            continue
        role = entry.get("role")
        content = entry.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        if role == "user":
            messages.append({"role": "customer", "text": content})
        elif role == "assistant":
            messages.append({"role": "genie", "text": content})
    return messages


def is_session_envelope(data: dict[str, Any] | None) -> bool:
    return (
        isinstance(data, dict)
        and data.get("version") == 2
        and isinstance(data.get("sessions"), list)
    )


def unwrap_session_envelope(raw_state: dict[str, Any] | None) -> dict[str, Any]:
    if raw_state is None:
        return {"version": 2, "active_session_id": None, "sessions": []}
    if is_session_envelope(raw_state):
        return deepcopy(raw_state)
    # Upgrade legacy single-session v1 state in place without losing history.
    raw_history = raw_state.get("history") if isinstance(raw_state, dict) else None
    messages = messages_from_llm_history(raw_history if isinstance(raw_history, list) else [])
    if not messages:
        return {"version": 2, "active_session_id": None, "sessions": []}
    legacy_id = "legacy"
    return {
        "version": 2,
        "active_session_id": legacy_id,
        "sessions": [
            {
                "id": legacy_id,
                "title": summarize_session_title(messages),
                "updated_at": datetime.now(UTC).isoformat(),
                "messages": messages,
                "state": deepcopy(raw_state),
            }
        ],
    }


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
            current = self._memory.get(customer_id)
            if previous is not None and current is not None and current != previous:
                self._memory[customer_id] = _merge_session_envelope(current, previous, state)
            else:
                self._memory[customer_id] = deepcopy(state)
            return
        with self._database.transaction() as connection:
            payload = state
            if previous is not None:
                row = connection.execute(
                    "select state from twiggy_private.chat_sessions where customer_id = %s for update",
                    (customer_id,),
                ).fetchone()
                if row is not None and isinstance(row[0], dict) and row[0] != previous:
                    payload = _merge_session_envelope(row[0], previous, state)
            connection.execute(
                """
                insert into twiggy_private.chat_sessions (customer_id, state, updated_at)
                values (%s, %s, now())
                on conflict (customer_id)
                do update set state = excluded.state, updated_at = excluded.updated_at
                """,
                (customer_id, Jsonb(payload)),
            )

    def delete(self, customer_id: UUID) -> None:
        if self._database is None:
            self._memory.pop(customer_id, None)
            return
        with self._database.transaction() as connection:
            connection.execute(
                "delete from twiggy_private.chat_sessions where customer_id = %s",
                (customer_id,),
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


def _merge_session_envelope(
    current: dict[str, Any],
    previous: dict[str, Any],
    desired: dict[str, Any],
) -> dict[str, Any]:
    if not (
        is_session_envelope(current)
        and is_session_envelope(previous)
        and is_session_envelope(desired)
    ):
        return deepcopy(desired)
    current_by_id = {
        s["id"]: s for s in current["sessions"] if isinstance(s, dict) and isinstance(s.get("id"), str)
    }
    previous_by_id = {
        s["id"]: s for s in previous["sessions"] if isinstance(s, dict) and isinstance(s.get("id"), str)
    }
    desired_by_id = {
        s["id"]: s for s in desired["sessions"] if isinstance(s, dict) and isinstance(s.get("id"), str)
    }

    merged_sessions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sid, d_session in desired_by_id.items():
        seen.add(sid)
        p_session = previous_by_id.get(sid)
        c_session = current_by_id.get(sid)
        if c_session is not None and p_session is not None and d_session == p_session:
            merged_sessions.append(deepcopy(c_session))
        else:
            merged_sessions.append(deepcopy(d_session))
    for sid, c_session in current_by_id.items():
        if sid not in seen and sid not in previous_by_id:
            merged_sessions.append(deepcopy(c_session))

    active_id = desired.get("active_session_id")
    if active_id is None and active_id == previous.get("active_session_id"):
        active_id = current.get("active_session_id")

    return {
        "version": 2,
        "active_session_id": active_id,
        "sessions": merged_sessions[-MAX_SAVED_SESSIONS:],
    }


def find_session(envelope: dict[str, Any], session_id: str | None) -> dict[str, Any] | None:
    if not session_id:
        return None
    for item in envelope.get("sessions", []):
        if isinstance(item, dict) and item.get("id") == session_id:
            return item
    return None


def summarize_sessions(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    active_id = envelope.get("active_session_id")
    items: list[dict[str, Any]] = []
    for entry in envelope.get("sessions", []):
        if not isinstance(entry, dict):
            continue
        sid = entry.get("id")
        if not isinstance(sid, str) or not sid:
            continue
        raw_messages = entry.get("messages")
        messages = raw_messages if isinstance(raw_messages, list) else []
        title = entry.get("title")
        if not isinstance(title, str) or not title.strip():
            title = summarize_session_title(messages)
        updated_at = entry.get("updated_at")
        if not isinstance(updated_at, str) or not updated_at:
            updated_at = datetime.now(UTC).isoformat()
        items.append(
            {
                "id": sid,
                "title": title,
                "updated_at": updated_at,
                "message_count": len(messages),
                "active": sid == active_id,
            }
        )
    items.sort(key=lambda s: s["updated_at"], reverse=True)
    return items


def session_messages(envelope: dict[str, Any], session_id: str | None = None) -> tuple[str | None, list[dict[str, str]]]:
    target_id = session_id or envelope.get("active_session_id")
    target = find_session(envelope, target_id)
    messages: list[dict[str, str]] = []
    if target is not None and isinstance(target.get("messages"), list):
        for entry in target["messages"]:
            if not isinstance(entry, dict):
                continue
            role = entry.get("role")
            text = entry.get("text")
            if role in {"customer", "genie"} and isinstance(text, str) and text.strip():
                messages.append({"role": role, "text": text})
    return (target.get("id") if target is not None else target_id), messages


def start_new_session(envelope: dict[str, Any]) -> str:
    current = find_session(envelope, envelope.get("active_session_id"))
    if current is not None and not current.get("messages"):
        return str(current["id"])
    session_id = uuid4().hex
    envelope["active_session_id"] = session_id
    return session_id


def activate_session(envelope: dict[str, Any], session_id: str) -> dict[str, Any]:
    target = find_session(envelope, session_id)
    if target is None:
        raise KeyError(session_id)
    envelope["active_session_id"] = session_id
    return target


def remove_session(envelope: dict[str, Any], session_id: str) -> dict[str, Any] | None:
    sessions = [
        item
        for item in envelope.get("sessions", [])
        if isinstance(item, dict) and item.get("id") != session_id
    ]
    if len(sessions) == len(envelope.get("sessions", [])):
        raise KeyError(session_id)
    envelope["sessions"] = sessions
    if envelope.get("active_session_id") != session_id:
        return find_session(envelope, envelope.get("active_session_id"))
    if not sessions:
        envelope["active_session_id"] = None
        return None
    sessions.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    envelope["active_session_id"] = sessions[0].get("id")
    return sessions[0]


def record_session_turn(
    envelope: dict[str, Any],
    active_id: str,
    user_message: str,
    assistant_reply: str | None,
    serialized_state: dict[str, Any],
) -> None:
    existing = find_session(envelope, active_id)
    messages: list[dict[str, str]] = (
        deepcopy(existing["messages"])
        if existing is not None and isinstance(existing.get("messages"), list)
        else []
    )
    messages.append({"role": "customer", "text": user_message})
    if assistant_reply and assistant_reply.strip():
        messages.append({"role": "genie", "text": assistant_reply})
    messages = messages[-MAX_SESSION_MESSAGES:]
    updated_entry = {
        "id": active_id,
        "title": summarize_session_title(messages),
        "updated_at": datetime.now(UTC).isoformat(),
        "messages": messages,
        "state": serialized_state,
    }
    remaining = [
        item
        for item in envelope.get("sessions", [])
        if isinstance(item, dict) and item.get("id") != active_id
    ]
    remaining.append(updated_entry)
    remaining.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    envelope["sessions"] = remaining[:MAX_SAVED_SESSIONS]
    envelope["active_session_id"] = active_id
