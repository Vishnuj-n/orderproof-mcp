from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from twiggy_genie.catalog import (
    Dish,
    Menu,
    RestaurantSearch,
    SearchResults,
)
from twiggy_genie.chat_catalog import _catalog_label
from twiggy_genie.chat_intent import (
    TurnConstraints,
    dish_words,
    extract_dish_ids,
    extract_restaurant_ids,
    is_swap_request,
    mentions_dish_price,
    requested_servings_dish,
    swap_source_words,
    wants_mild,
)
from twiggy_genie.chat_model import ChatAddition
from twiggy_genie.chat_review import (
    EMPTY_CART_QUESTION,
    REFUSAL_EXPLANATIONS,
    over_cap,
    preview_cart,
)
from twiggy_genie.commerce import (
    Cart,
    CartAddition,
    CartEdit,
    CartItem,
)


@dataclass
class SwapChoice:
    revision: int
    edit: CartEdit
    original_name: str = ""
    replacement_name: str = ""
    unit_price: int | None = None


def swap_line(cart: Cart, message: str) -> CartItem | None:
    # Match the source before "for", "with" or "to", so a replacement mentioned
    # later in the sentence cannot identify the line to remove.
    source_words = swap_source_words(message)
    candidates = [
        line for line in cart.items
        if not source_words or line.dish_id.casefold() in source_words
        or source_words <= set(dish_words(line.name))
    ]
    return candidates[0] if len(candidates) == 1 else None


def offer_swap(
    turn: Any, state: Any, line: CartItem, selected: Dish, quantity: int,
) -> None:
    if quantity <= 0:
        turn.reply = "How many servings should the replacement have?"
        return
    edit = CartEdit(dish_id=line.dish_id, quantity=quantity, replacement_dish_id=selected.id)
    state.swap = SwapChoice(
        turn.cart.revision,
        edit,
        original_name=_catalog_label(line.name, "current dish"),
        replacement_name=_catalog_label(selected.name, "selected dish"),
        unit_price=selected.price,
    )
    turn.reply = (
        f"Replace {_catalog_label(line.name, line.dish_id)} "
        f"with {quantity} × {_catalog_label(selected.name, selected.id)} "
        f"(₹{selected.price * quantity})? Say yes to confirm."
    )


def eligible_search_options(
    turn: Any, constraints: TurnConstraints, search: SearchResults
) -> list[tuple[Any, Any]]:
    quantity = constraints.quantity or 1
    return [
        (match.restaurant, dish)
        for match in (search.restaurants or search.alternatives)
        for dish in match.dishes
        if (constraints.cap is None or turn.cart.subtotal + quantity * dish.price <= constraints.cap)
        and (constraints.eta is None or dish.eta_minutes is not None and dish.eta_minutes <= constraints.eta)
    ][:3]


def offer_search_choices(
    turn: Any, state: Any, constraints: TurnConstraints, search: SearchResults
) -> None:
    quantity = constraints.quantity or 1
    options = eligible_search_options(turn, constraints, search)
    prefix = f"I couldn’t find an exact match in {search.city}. " if search.code == "no_matches" else ""
    if not options:
        turn.reply = prefix + "Which dish or constraint would you like to change?"
        return
    state.choice = (constraints, {dish.id: restaurant.id for restaurant, dish in options})
    state.choice_prices = {dish.id: dish.price for _, dish in options}
    state.choice_options = [
        {
            "number": idx,
            "dish_id": dish.id,
            "restaurant_id": restaurant.id,
            "dish_name": _catalog_label(dish.name, "menu item"),
            "restaurant_name": _catalog_label(restaurant.name, "restaurant"),
            "price": dish.price,
            "eta_minutes": dish.eta_minutes,
            "prep_minutes": dish.prep_minutes,
            "rating": dish.rating,
        }
        for idx, (restaurant, dish) in enumerate(options, start=1)
    ]
    choices = "\n".join(
        f"{idx}. {_catalog_label(dish.name, 'menu item')} from {_catalog_label(restaurant.name, 'restaurant')} — "
        f"₹{dish.price * quantity}"
        + (f" for {quantity}" if quantity != 1 else "")
        + (f", {dish.eta_minutes} min" if dish.eta_minutes is not None else "")
        for idx, (restaurant, dish) in enumerate(options, start=1)
    )
    turn.reply = f"{prefix}{choices}\nWhich one would you like me to add?"


async def suggest_milder(
    call: Callable[..., Awaitable[dict[str, Any]]],
    turn: Any,
    state: Any,
    message: str,
    constraints: TurnConstraints,
    observer: Any = None,
) -> None:
    line = swap_line(turn.cart, message)
    if line is None:
        turn.reply = "Which cart item would you like to replace?" if turn.cart.items else EMPTY_CART_QUESTION
        return
    restaurant_id = turn.cart.restaurant_id
    menu = await call("get_menu", {"restaurant_id": restaurant_id}, observer=observer)
    original = next(
        (dish for dish in menu.get("dishes", []) if dish["id"] == line.dish_id), None
    )
    if original is None:
        turn.reply = "I couldn’t verify the current dish’s spice level. Which dish should replace it?"
        return
    filters = RestaurantSearch(query=restaurant_id, max_eta_minutes=constraints.eta)
    result = await call(
        "search_restaurants",
        filters.model_dump(exclude_none=True),
        observer=observer,
    )
    matches = SearchResults.model_validate(result).restaurants if "restaurants" in result else []
    quantity = constraints.quantity if constraints.quantity is not None else line.quantity
    if quantity <= 0:
        turn.reply = "How many servings should the replacement have?"
        return
    candidates = [
        dish
        for match in matches
        if match.restaurant.id == restaurant_id
        for dish in match.dishes
        if dish.spice_level < original["spice_level"]
        and (constraints.cap is None
             or turn.cart.subtotal + quantity * dish.price - line.unit_price * line.quantity
             <= constraints.cap)
    ]
    if not candidates:
        turn.reply = "I couldn’t find an eligible milder dish at this restaurant. Which dish should replace it?"
        return
    original_words = set(dish_words(line.name))
    selected = min(
        candidates, key=lambda dish: (
            -len(original_words & set(dish_words(dish.name))), dish.spice_level, dish.price
        )
    )
    offer_swap(turn, state, line, selected, quantity)


async def add_from_search(
    call: Callable[..., Awaitable[dict[str, Any]]],
    verify_write: Callable[..., Awaitable[tuple[bool, bool]]],
    turn: Any,
    state: Any,
    search: SearchResults,
    constraints: TurnConstraints,
    message: str,
    observer: Any = None,
) -> bool:
    quantity = constraints.quantity if constraints.quantity is not None else 1
    if search.code != "matches" or quantity <= 0:
        return False
    # Search used this customer's current cart, saved restrictions, budget and delivery location.
    # Alternatives are proposals only and never authorize a write.
    requested_restaurants = extract_restaurant_ids(message)
    servings_words = set(dish_words(requested_servings_dish(message) or ""))
    candidates = [
        dish
        for match in search.restaurants
        if (not requested_restaurants or match.restaurant.id in requested_restaurants)
        and turn.cart.restaurant_id in (None, match.restaurant.id)
        for dish in match.dishes
        if _catalog_label(dish.name, dish.id) != dish.id
        and servings_words <= set(dish_words(dish.name))
        and (constraints.cap is None or turn.cart.subtotal + quantity * dish.price <= constraints.cap)
    ]
    if not candidates:
        return False
    mild = wants_mild(message)
    chosen = min(
        candidates, key=lambda dish: (dish.spice_level if mild else 0, dish.price, -dish.rating)
    )
    addition = CartAddition(dish_id=chosen.id, quantity=quantity)
    allowed, _ = await verify_write(
        turn,
        state,
        message,
        "add_to_cart",
        addition.model_dump(exclude_none=True),
        constraints,
        search,
        observer=observer,
    )
    if not allowed:
        return True
    await apply_edit(call, turn, state, "add_to_cart", addition, observer=observer)
    return True


async def resolve_dish_ids(
    call: Callable[..., Awaitable[dict[str, Any]]],
    turn: Any,
    message: str,
    observer: Any = None,
) -> dict[str, str]:
    if is_swap_request(message):
        return {}
    exact_ids = sorted(extract_dish_ids(message))
    if len(exact_ids) != 1:
        return {}
    dish_id = exact_ids[0]
    if turn.cart.restaurant_id and any(item.dish_id == dish_id for item in turn.cart.items):
        return {dish_id: turn.cart.restaurant_id}
    result = await call("search_restaurants", {"query": dish_id}, observer=observer)
    if result.get("code") != "matches":
        return {}
    search = SearchResults.model_validate(result)
    for match in search.restaurants:
        if any(dish.id == dish_id for dish in match.dishes):
            return {dish_id: match.restaurant.id}
    return {}


async def _prepare_cart_edit(
    call: Callable[..., Awaitable[dict[str, Any]]],
    turn: Any,
    state: Any,
    args: CartEdit,
    constraints: TurnConstraints,
    observer: Any = None,
) -> bool:
    """Validate and prepare a ``CartEdit``; return True to call ``apply_edit``."""
    if not turn.cart.items:
        turn.reply = EMPTY_CART_QUESTION
        return False
    line = next((item for item in turn.cart.items if item.dish_id == args.dish_id), None)
    if args.replacement_dish_id is not None:
        if line is None:
            turn.reply = "Which cart item would you like to replace?"
            return False
        menu = await call(
            "get_menu",
            {"restaurant_id": turn.cart.restaurant_id},
            observer=observer,
        )
        selected = next(
            (Dish.model_validate(dish) for dish in menu.get("dishes", [])
             if dish["id"] == args.replacement_dish_id),
            None,
        )
        if selected is None or selected.id == line.dish_id:
            turn.reply = "Which different dish from this restaurant should replace it?"
            return False
        quantity = constraints.quantity if constraints.quantity is not None else line.quantity
        if not over_cap(
            turn, constraints, selected.price * quantity - line.unit_price * line.quantity
        ):
            offer_swap(turn, state, line, selected, quantity)
        return False
    if line is None:
        turn.reply = "Which cart item and quantity would you like to change?"
        return False
    quantity = constraints.quantity if constraints.quantity is not None else args.quantity
    if quantity <= 0:
        turn.reply = "What quantity would you like for that cart item?"
        return False
    args.quantity = quantity
    return not over_cap(turn, constraints, line.unit_price * (args.quantity - line.quantity))


def _offer_variant_choices(
    turn: Any,
    state: Any,
    restaurant_name: str,
    selected_label: str,
    variants: list[Dish],
    quantity: int,
    budget: int,
    constraints: TurnConstraints,
) -> None:
    choices_lines = []
    eligible = {}
    eligible_options = []
    same_price = len({dish.price for dish in variants}) < len(variants)
    for idx, dish in enumerate(variants, start=1):
        total = dish.price * quantity
        if quantity == 1:
            cost = f"₹{dish.price}"
        else:
            cost = f"₹{dish.price} each, ₹{total} for {quantity}"
        if same_price:
            cost += f", {dish.prep_minutes} min prep, rating {dish.rating}"
        limit = constraints.cap if constraints.cap is not None else budget
        if turn.cart.subtotal + total > limit:
            cost += f", above the ₹{limit} budget"
        else:
            eligible[dish.id] = dish.restaurant_id
            eligible_options.append(
                {
                    "number": idx,
                    "dish_id": dish.id,
                    "restaurant_id": dish.restaurant_id,
                    "dish_name": _catalog_label(dish.name, "menu item"),
                    "restaurant_name": restaurant_name,
                    "price": dish.price,
                    "eta_minutes": None,
                    "prep_minutes": dish.prep_minutes,
                    "rating": dish.rating,
                }
            )
        choices_lines.append(f"{idx}. {selected_label} — {cost}")
    choices = "\n".join(choices_lines)
    state.choice = (constraints, eligible)
    state.choice_prices = {
        dish.id: dish.price for dish in variants if dish.id in eligible
    }
    state.choice_options = eligible_options
    turn.reply = f"Which {selected_label} option do you want?\n{choices}"


async def _prepare_addition(
    call: Callable[..., Awaitable[dict[str, Any]]],
    turn: Any,
    state: Any,
    message: str,
    args: ChatAddition,
    budget: int,
    constraints: TurnConstraints,
    search: SearchResults | None,
    resolved_dishes: dict[str, str] | None = None,
    observer: Any = None,
    pending_choice_ids: set[str] | None = None,
) -> bool:
    """Validate and prepare a ``ChatAddition``; return True to call ``apply_edit``."""
    identifiers = extract_dish_ids(message)
    restaurant_ids = extract_restaurant_ids(message)
    if not restaurant_ids and resolved_dishes and args.dish_id in resolved_dishes:
        args.restaurant_id = resolved_dishes[args.dish_id]
    if (identifiers and identifiers != {args.dish_id}) or (
        restaurant_ids and restaurant_ids != {args.restaurant_id}
    ):
        turn.error = "requested_dish_mismatch"
        turn.reply = "Which dish should I add?"
        return False
    if constraints.quantity is not None:
        if constraints.quantity <= 0:
            turn.reply = "How many servings would you like to add?"
            return False
        args.quantity = constraints.quantity
    menu = await call(
        "get_menu",
        {
            "restaurant_id": args.restaurant_id,
        },
        observer=observer,
    )
    if "code" in menu:
        turn.error = menu["code"]
        turn.reply = "Which restaurant should I use?"
        return False
    menu_obj = Menu.model_validate(menu)
    dishes = menu_obj.dishes
    selected = next((dish for dish in dishes if dish.id == args.dish_id), None)
    if selected is None:
        turn.error = "unknown_dish"
        turn.reply = "Which dish from the menu should I add?"
        return False
    selected_label = _catalog_label(selected.name, selected.id)
    if not identifiers and selected_label == selected.id:
        if search is not None:
            offer_search_choices(turn, state, constraints, search)
        else:
            turn.reply = "Which dish would you like me to add?"
        return False
    variants = sorted(
        (dish for dish in dishes if dish.name.casefold() == selected.name.casefold()),
        key=lambda dish: dish.price,
    )
    priced = [
        dish for dish in variants
        if mentions_dish_price(message, dish.price)
    ]
    if (
        not identifiers
        and not (pending_choice_ids and selected.id in pending_choice_ids)
        and len(variants) > 1
        and priced != [selected]
    ):
        restaurant_name = _catalog_label(menu_obj.restaurant.name, "restaurant")
        _offer_variant_choices(
            turn,
            state,
            restaurant_name,
            selected_label,
            variants,
            args.quantity,
            budget,
            constraints,
        )
        return False
    if over_cap(turn, constraints, selected.price * args.quantity):
        return False
    if constraints.eta is not None:
        eligible = await call(
            "search_restaurants",
            {"query": selected.id, "max_eta_minutes": constraints.eta},
            observer=observer,
        )
        if not any(
            dish["id"] == selected.id
            for match in eligible.get("restaurants", [])
            for dish in match["dishes"]
        ):
            turn.reply = (
                f"I couldn’t verify {selected_label} within {constraints.eta} minutes. "
                "Would you like to choose another dish?"
            )
            return False
    return True


async def perform_edit(
    call: Callable[..., Awaitable[dict[str, Any]]],
    turn: Any,
    state: Any,
    message: str,
    tool: str,
    args: BaseModel,
    budget: int,
    constraints: TurnConstraints,
    search: SearchResults | None,
    resolved_dishes: dict[str, str] | None = None,
    observer: Any = None,
    clef_verified: bool = False,
    pending_choice_ids: set[str] | None = None,
) -> None:
    if isinstance(args, CartEdit):
        if not await _prepare_cart_edit(call, turn, state, args, constraints, observer=observer):
            return
    elif isinstance(args, ChatAddition) and not await _prepare_addition(
        call,
        turn,
        state,
        message,
        args,
        budget,
        constraints,
        search,
        resolved_dishes=resolved_dishes,
        observer=observer,
        pending_choice_ids=pending_choice_ids,
    ):
        return
    await apply_edit(call, turn, state, tool, args, observer=observer)


async def apply_edit(
    call: Callable[..., Awaitable[dict[str, Any]]],
    turn: Any,
    state: Any,
    tool: str,
    args: CartAddition | CartEdit,
    observer: Any = None,
) -> None:
    payload = await call(
        tool,
        args.model_dump(exclude={"restaurant_id"}, exclude_none=True),
        observer=observer,
    )
    if "code" in payload:
        turn.error = payload["code"]
        await recover_refusal(call, turn, args, observer=observer)
        return
    turn.cart = Cart.model_validate(payload)
    if turn.cart.items:
        await preview_cart(call, turn, state, observer=observer)
    else:
        turn.reply = "Your cart is empty."


async def recover_refusal(
    call: Callable[..., Awaitable[dict[str, Any]]],
    turn: Any,
    args: BaseModel,
    observer: Any = None,
) -> None:
    turn.reply = REFUSAL_EXPLANATIONS.get(turn.error or "", "The requested cart change was refused.")
    if not isinstance(args, ChatAddition) or turn.error not in {
        "allergen_conflict",
        "diet_conflict",
    }:
        return
    if observer is not None:
        observer.publish_reply(turn.reply)
    payload = await call(
        "search_restaurants",
        {"query": args.restaurant_id},
        observer=observer,
    )
    if payload.get("code") not in {"matches", "no_matches"}:
        return
    results = SearchResults.model_validate(payload)
    if results.restaurants and results.restaurants[0].dishes:
        option = results.restaurants[0].dishes[0]
        turn.reply += f" Would you like {_catalog_label(option.name, option.id)} at ₹{option.price} instead?"
