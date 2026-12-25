from __future__ import annotations

import re
from dataclasses import dataclass

from twiggy_genie.catalog import Dish
from twiggy_genie.domain import Diet

DISH_ID = re.compile(r"\bD\d{4}\b", re.IGNORECASE)
_RESTAURANT_ID = re.compile(r"\bR\d{3}\b")
AMOUNT = r"(?:₹\s*|rs\.?\s*)?(\d[\d,]*)\b"
CAP = re.compile(
    rf"\b(?:under|at most|up to|max(?:imum)?(?: of)?|budget(?: of| is)?)\s+{AMOUNT}"
    rf"|{AMOUNT}\s*(?:rupees\s*)?(?:ke andar|or less)\b",
    re.IGNORECASE,
)
ETA = re.compile(r"\b(?:in|within|under|at most)\s+(\d+)\s*(?:minutes?|mins?)\b", re.IGNORECASE)
COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10}
COUNT = r"\d+|one|two|three|four|five|ten"
SERVINGS = re.compile(
    rf"\b(?:for|order|add|get me|make it)\s+({COUNT})\b|\b({COUNT})\s+(?:servings|portions)\b",
    re.IGNORECASE,
)
_CART_QUANTITY = re.compile(
    rf"\bto\s+({COUNT})(?:\s+(?:servings|portions))?[.!]?$", re.IGNORECASE
)
_CART_PREVIEW = re.compile(r"\b(?:preview|review|cart)\b", re.IGNORECASE)
_APPROVAL = re.compile(
    r"(?:yes|confirm|place (?:the |my )?order|yes[, ]+place (?:the |my )?order|"
    r"haan|haan?[, ]+(?:ab )?order kar do|order kar do|approve)[.!]?",
    re.IGNORECASE,
)
_VAGUE_ORDER = re.compile(r"(?:order\s+)?something\s+(?:nice|good|tasty)[.!]?", re.IGNORECASE)
_EMPTY_CART_QUANTITY_EDIT = re.compile(
    rf"(?:make it|set it to|change it to)\s+(?:{COUNT})[.!]?", re.IGNORECASE
)
EDIT_REQUEST = re.compile(
    r"\b(?:make it|set|change|increase|decrease|remove|delete|do kar do)\b", re.IGNORECASE
)
SWAP_REQUEST = re.compile(r"\b(?:swap|replace)\b", re.IGNORECASE)
LESS_SPICY = re.compile(r"\b(?:less spicy|milder)\b", re.IGNORECASE)
POLITE_REQUEST = r"^(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?"
DELEGATED_MEAL = re.compile(
    POLITE_REQUEST + r"(?:order|get me)\s+(?:"
    r"something\s+(?:spicy|mild)\b|"
    r"a\s+(?:(?:light|jain|veg|vegetarian|eggetarian|nonveg|spicy|mild)\s+)*(?:meal|lunch|dinner)\b)",
    re.IGNORECASE,
)
DISH_FOR_SERVINGS = re.compile(
    rf"^(?P<dish>[\w -]+?)\s+for\s+(?:{COUNT})[.!]?$", re.IGNORECASE
)
ADD_REQUEST = re.compile(
    POLITE_REQUEST + r"(?:add|order|get me|i (?:want|would like))\b|"
    r"\b(?:chahiye|mangwa do|cart mein daal do)\b",
    re.IGNORECASE,
)
NEGATED_WRITE = re.compile(
    r"\b(?:don['’]t|do not|never)\s+(?:add|order|put|swap|replace)\b", re.IGNORECASE
)
_GENERIC_MEAL_WORDS = {
    "something", "spicy", "mild", "light", "veg", "vegetarian", "jain",
    "eggetarian", "nonveg", "meal", "lunch", "dinner", "a",
}


def requested_servings_dish(message: str) -> str | None:
    match = DISH_FOR_SERVINGS.fullmatch(message)
    if match and len(dish_words(match["dish"])) >= 2 and not re.search(
        r"\b(?:can|could|would|what|which|suggest|show|recommend|find|need|want|something)\b",
        match["dish"], re.IGNORECASE,
    ):
        return match["dish"]
    return None


@dataclass(frozen=True)
class TurnConstraints:
    cap: int | None
    eta: int | None
    quantity: int | None

    @classmethod
    def from_message(cls, message: str, cap: int | None) -> TurnConstraints:
        for amount in CAP.finditer(message):
            if not re.match(r"\s*(?:mins?|minutes?|hours?)\b", message[amount.end():], re.IGNORECASE):
                cap = int((amount[1] or amount[2]).replace(",", ""))
        eta = ETA.search(message)
        count = SERVINGS.search(message)
        quantity = None
        if count:
            word = (count[1] or count[2]).casefold()
            quantity = int(word) if word.isdecimal() else COUNTS[word]
        if re.search(r"\bdo kar do\b", message, re.IGNORECASE):
            quantity = 2
        return cls(cap, int(eta[1]) if eta else None, quantity)


def dish_words(text: str) -> list[str]:
    return [
        word[:-1] if len(word) > 4 and word.endswith("s") else word
        for word in re.findall(r"\w+", text.casefold())
    ]


def names_dish(message: str, dish: Dish) -> bool:
    customer_words = set(dish_words(message))
    base = dish_words(dish.name.partition("(")[0])
    return bool(base and set(base) <= customer_words)


def is_dish_id(text: str) -> bool:
    """Return whether ``text`` is an exact dish ID."""
    return DISH_ID.fullmatch(text) is not None


def extract_dish_ids(text: str) -> set[str]:
    """Return all normalized dish IDs mentioned in ``text``."""
    return set(DISH_ID.findall(text.upper()))


def extract_restaurant_ids(text: str) -> set[str]:
    """Return all normalized restaurant IDs mentioned in ``text``."""
    return set(_RESTAURANT_ID.findall(text.upper()))


def is_approval(message: str) -> bool:
    """Return whether ``message`` is an explicit customer approval."""
    return _APPROVAL.fullmatch(message) is not None


def is_cart_preview_request(message: str) -> bool:
    """Return whether ``message`` asks to review or preview the cart."""
    return _CART_PREVIEW.search(message) is not None


def is_negated_write(message: str) -> bool:
    """Return whether ``message`` explicitly prohibits adding or modifying the cart."""
    return NEGATED_WRITE.search(message) is not None


def is_vague_order_request(message: str) -> bool:
    """Return whether ``message`` is an underspecified 'something nice/good/tasty' request."""
    return _VAGUE_ORDER.fullmatch(message) is not None


def is_empty_cart_quantity_edit(message: str) -> bool:
    """Return whether ``message`` is a bare quantity edit with no dish target."""
    return _EMPTY_CART_QUANTITY_EDIT.fullmatch(message) is not None


def is_swap_request(message: str) -> bool:
    """Return whether ``message`` asks to swap or replace a cart item."""
    return SWAP_REQUEST.search(message) is not None


def is_milder_swap_request(message: str) -> bool:
    """Return whether ``message`` asks to swap a cart item for a milder dish."""
    return SWAP_REQUEST.search(message) is not None and LESS_SPICY.search(message) is not None


def swap_source_words(message: str) -> set[str]:
    """Extract normalized words identifying the cart item to replace."""
    source = re.split(
        r"\b(?:for|with|to)\b",
        SWAP_REQUEST.split(message, maxsplit=1)[-1],
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    return set(dish_words(source)) - {"the", "my", "this", "it"}


def is_delegated_meal_request(message: str) -> bool:
    """Return whether ``message`` delegates choosing a meal to Genie."""
    return DELEGATED_MEAL.match(message) is not None and "?" not in message.rstrip("?")


def is_generic_meal_query(query: str) -> bool:
    """Return whether ``query`` contains only generic meal or dietary words."""
    return set(dish_words(query)) <= _GENERIC_MEAL_WORDS


def requested_diet(message: str) -> Diet | None:
    """Return the dietary restriction explicitly named in ``message``, if any."""
    if re.search(r"\bjain\b", message, re.IGNORECASE):
        return "jain"
    if re.search(r"\b(?:veg|vegetarian)\b", message, re.IGNORECASE):
        return "veg"
    if re.search(r"\beggetarian\b", message, re.IGNORECASE):
        return "eggetarian"
    return None


def wants_spicy(message: str) -> bool:
    """Return whether ``message`` asks for spicy food without negating spice."""
    return bool(
        re.search(r"\bspicy\b", message, re.IGNORECASE)
        and not re.search(r"\b(?:not|less|no)\s+spicy\b", message, re.IGNORECASE)
    )


def wants_mild(message: str) -> bool:
    """Return whether ``message`` asks for a light or mild dish."""
    return bool(re.search(r"\b(?:light|mild)\b", message, re.IGNORECASE))


def is_add_request(message: str) -> bool:
    """Return whether ``message`` asks to add or order a dish."""
    return ADD_REQUEST.search(message) is not None


def _strip_polite_prefix(message: str) -> str:
    """Strip a leading polite request prefix from ``message``."""
    return re.sub(POLITE_REQUEST, "", message, count=1, flags=re.IGNORECASE)


def is_valid_cart_edit_request(message: str) -> bool:
    """Return whether ``message`` is a valid cart quantity or removal edit."""
    request = _strip_polite_prefix(message)
    hinglish_edit = re.search(r"\bdo kar do[.!]?$", request, re.IGNORECASE)
    return bool(
        (EDIT_REQUEST.match(request) or hinglish_edit)
        and not re.search(r"\b(?:address|destination)\b", request, re.IGNORECASE)
    )


def parse_cart_edit_quantity(message: str, constraints: TurnConstraints) -> int | None:
    """Parse the target quantity for a cart edit, returning ``0`` for removal."""
    request = _strip_polite_prefix(message)
    if re.match(r"(?:remove|delete)\b", request, re.IGNORECASE):
        return 0
    if constraints.quantity is not None:
        return constraints.quantity
    if amount := _CART_QUANTITY.search(request):
        word = amount[1].casefold()
        return int(word) if word.isdecimal() else COUNTS[word]
    return None


def mentions_dish_price(message: str, price: int) -> bool:
    """Return whether ``message`` disambiguates a dish variant by its ``price``."""
    return bool(
        re.search(
            rf"(?:₹\s*|rs\.?\s*){price}\b|\b{price}\s+wala\b",
            message,
            re.IGNORECASE,
        )
    )
