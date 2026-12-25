from __future__ import annotations

import re
from dataclasses import dataclass

from twiggy_genie.catalog import Dish

DISH_ID = re.compile(r"\bD\d{4}\b", re.IGNORECASE)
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
EDIT_REQUEST = re.compile(
    r"\b(?:make it|set|change|increase|decrease|remove|delete|do kar do)\b", re.IGNORECASE
)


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
