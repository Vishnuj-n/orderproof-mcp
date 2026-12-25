"""Core domain types, allergen taxonomy, and demo location constants."""

from collections.abc import Iterable
from re import sub
from typing import Annotated, Literal

from pydantic import StringConstraints

from twiggy_genie.delivery import Coordinates

type City = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
type Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
type NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

KNOWN_ALLERGENS: frozenset[str] = frozenset(
    {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}
)

ALLERGEN_ALIASES: dict[str, str] = {
    "eggs": "egg",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "ground_nut": "peanut",
    "ground_nuts": "peanut",
    "mungfali": "peanut",
    "mungphali": "peanut",
    "moongfali": "peanut",
    "moongphali": "peanut",
    "singdana": "peanut",
    "shengdana": "peanut",
    "tree_nuts": "tree_nut",
    "nut": "nuts",
    "milk": "dairy",
    "milk_products": "dairy",
    "dairy_products": "dairy",
    "cow_milk": "dairy",
    "cow's_milk": "dairy",
    "casein": "dairy",
    "whey": "dairy",
    "lactose": "dairy",
    "soya": "soy",
    "soybean": "soy",
    "soybeans": "soy",
    "wheat": "gluten",
    "crustacean": "shellfish",
    "crustaceans": "shellfish",
}

BROAD_ALLERGEN_EXPANSIONS: dict[str, frozenset[str]] = {
    "nuts": frozenset({"peanut", "tree_nut"}),
}

_TRACE_PREFIX = (
    r"^(?:may\s+contain\s+(?:traces?\s+of\s+)?|traces?\s+of\s+|contains?\s+(?:traces?\s+of\s+)?)+"
)
_TRACE_SUFFIX = r"(?:\s+traces?)+$"


def canonical_allergen(tag: str) -> str:
    """Normalize an allergen tag to its canonical form."""
    spaced = sub(r"[\s_-]+", " ", tag.strip().casefold())
    cleaned = sub(_TRACE_SUFFIX, "", sub(_TRACE_PREFIX, "", spaced)).strip()
    normalized = cleaned.replace(" ", "_")
    return ALLERGEN_ALIASES.get(normalized, normalized)


def expand_allergen(tag: str) -> frozenset[str]:
    """Expand a broad allergen tag (such as 'nuts') into canonical allergens."""
    canonical = canonical_allergen(tag)
    return BROAD_ALLERGEN_EXPANSIONS.get(canonical, frozenset({canonical}))


def unrecognized_allergens(tags: Iterable[str]) -> list[str]:
    """Return unique canonical allergen tags not in KNOWN_ALLERGENS or BROAD_ALLERGEN_EXPANSIONS."""
    seen: list[str] = []
    for tag in tags:
        canonical = canonical_allergen(tag)
        if (
            canonical not in KNOWN_ALLERGENS
            and canonical not in BROAD_ALLERGEN_EXPANSIONS
            and canonical not in seen
        ):
            seen.append(canonical)
    return seen


DEMO_ADDRESSES: dict[City, str] = {
    "Bengaluru": "Cubbon Park, Bengaluru",
    "Mumbai": "Gateway of India, Mumbai",
    "Delhi": "India Gate, Delhi",
    "Hyderabad": "Charminar, Hyderabad",
    "Chennai": "Marina Beach, Chennai",
    "Pune": "Shaniwar Wada, Pune",
}

DEMO_COORDINATES: dict[City, Coordinates] = {
    "Bengaluru": Coordinates(lat=12.9763, lng=77.5929),
    "Mumbai": Coordinates(lat=18.9220, lng=72.8347),
    "Delhi": Coordinates(lat=28.6129, lng=77.2295),
    "Hyderabad": Coordinates(lat=17.3616, lng=78.4747),
    "Chennai": Coordinates(lat=13.0500, lng=80.2824),
    "Pune": Coordinates(lat=18.5195, lng=73.8553),
}
