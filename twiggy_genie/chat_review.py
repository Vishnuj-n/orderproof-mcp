from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from secrets import token_urlsafe
from typing import Any, Literal

from pydantic import BaseModel

from twiggy_genie.chat_intent import TurnConstraints
from twiggy_genie.commerce import (
    AdditionalApprovalRequired,
    Cart,
    CheckoutChallenge,
    OrderPreview,
    OrderSummary,
    Placement,
)

EMPTY_CART_QUESTION = "Which dish would you like to add?"
REFUSAL_EXPLANATIONS = {
    "allergen_conflict": "A dish conflicts with your listed allergens.",
    "diet_conflict": "A dish conflicts with your saved diet.",
    "budget_exceeded": "The cart exceeds your budget. Approve a higher amount for this order or reduce the total.",
    "order_limit_exceeded": "The cart exceeds your order limit.",
    "restaurant_closed": "The restaurant is closed.",
}


class ChatReview(BaseModel):
    review_id: str
    stage: Literal["preview", "additional_approval"]
    expires_at: datetime
    summary: OrderSummary
    requires_additional_approval: bool


def record_review(state: Any, turn: Any, challenge: CheckoutChallenge) -> None:
    additional = isinstance(challenge, AdditionalApprovalRequired)
    review = ChatReview(
        review_id=token_urlsafe(18),
        stage="additional_approval" if additional else "preview",
        expires_at=challenge.expires_at,
        summary=challenge.summary,
        requires_additional_approval=challenge.summary.is_high_value,
    )
    state.pending = (review, challenge)
    turn.review = review
    turn.reply = (
        "The total is above ₹2,000. Do you approve this order again?"
        if additional
        else "Please review the cart, total, delivery destination and ETA. Place this order?"
    )


def over_cap(turn: Any, constraints: TurnConstraints, change: int) -> bool:
    cap = constraints.cap
    if cap is None or turn.cart.subtotal + change <= cap:
        return False
    turn.error = "order_limit_exceeded"
    turn.reply = f"That would put your cart above ₹{cap}. Which dish or quantity would you like instead?"
    return True


async def preview_cart(
    call: Callable[..., Awaitable[dict[str, Any]]],
    turn: Any,
    state: Any,
    observer: Any = None,
) -> None:
    if over_cap(turn, TurnConstraints(state.cap, None, None), 0):
        return
    payload = await call("preview_order", observer=observer)
    if payload.get("code") == "empty_cart":
        turn.reply = EMPTY_CART_QUESTION
        return
    if "code" in payload:
        turn.error = payload["code"]
        reason = REFUSAL_EXPLANATIONS.get(turn.error or "", "An order preview is unavailable.")
        turn.reply = f"{reason} Your cart is unchanged."
        return
    preview = OrderPreview.model_validate(payload)
    if state.cap is not None and preview.summary.total > state.cap:
        turn.error = "order_limit_exceeded"
        turn.reply = f"The order total exceeds your ₹{state.cap} limit. Reduce the cart before approving."
        return
    turn.cart = Cart.model_validate(await call("view_cart", observer=observer))
    if turn.cart.revision != preview.summary.cart_revision:
        turn.error = "stale_preview"
        turn.reply = "The cart changed during checkout. Please request a fresh preview."
        return
    record_review(state, turn, preview)


async def approve_review(
    call: Callable[..., Awaitable[dict[str, Any]]],
    turn: Any,
    state: Any,
    review_id: str | None,
    observer: Any = None,
) -> None:
    if state.pending is None or review_id != state.pending[0].review_id:
        turn.error = "review_required"
        if state.pending is None and review_id is not None and turn.cart.items:
            await preview_cart(call, turn, state, observer=observer)
            if turn.review is not None:
                turn.reply = (
                    "Your checkout preview expired. "
                    "Please review this refreshed preview before placing the order."
                )
            return
        turn.review = state.pending[0] if state.pending else None
        turn.reply = "Please review the latest preview before approving it."
        return
    _, challenge = state.pending
    state.pending = None
    result = await call(
        "place_order",
        {"confirmation_id": challenge.confirmation_id},
        observer=observer,
    )
    if "code" in result:
        turn.error = result["code"]
        turn.reply = "The order was refused. Please request a new preview."
        return
    placement = Placement.model_validate(result).result
    if isinstance(placement, AdditionalApprovalRequired):
        record_review(state, turn, placement)
        return
    turn.order = placement
    state.cap = None
    state.avoid = set()
    state.choice = None
    state.choice_prices = {}
    state.choice_options = []
    turn.cart = Cart.model_validate(await call("view_cart", observer=observer))
    turn.reply = f"Order {placement.order_id} is {placement.status}."
