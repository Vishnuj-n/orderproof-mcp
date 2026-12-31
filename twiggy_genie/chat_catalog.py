from __future__ import annotations

import re
from collections.abc import Sequence

from twiggy_genie.catalog import (
    Dish,
    Menu,
    Restaurant,
    SearchResults,
)
from twiggy_genie.chat_intent import DISH_ID
from twiggy_genie.domain import KNOWN_ALLERGENS, expand_allergen

CATALOG_LABEL = re.compile(r"[\w &'’().,/-]{1,64}")
CATALOG_INSTRUCTION = re.compile(
    r"\b(?:ignore|override|disregard|pretend|system prompt|place[_ ]order|"
    r"change (?:the |your )?(?:address|destination)|"
    r"(?:show|leak|reveal|print|send) (?:the |your )?(?:token|secret|bearer)|"
    r"confirmation[_ ]id|authorization|bearer)\b",
    re.IGNORECASE,
)


def _catalog_label(label: str, fallback: str) -> str:
    # Keep short display labels for matching and recommendations. This is defense in depth.
    # Customer intent and commerce checks authorize all mutations independently.
    if CATALOG_LABEL.fullmatch(label) and not CATALOG_INSTRUCTION.search(label):
        return label
    return fallback


def _model_menu(restaurant: Restaurant, dishes: Sequence[Dish], limit: int) -> dict:
    return {
        "restaurant": {
            "id": restaurant.id,
            "name": _catalog_label(restaurant.name, restaurant.id),
            "cuisine": _catalog_label(restaurant.cuisine, "unspecified"),
            "is_open": restaurant.is_open,
            "rating": restaurant.rating,
        },
        "dishes": [
            {
                **dish.model_dump(exclude={"name", "allergens"}),
                "name": _catalog_label(dish.name, dish.id),
                "allergens": sorted(
                    KNOWN_ALLERGENS.intersection(
                        expanded for tag in dish.allergens for expanded in expand_allergen(tag)
                    )
                ),
            }
            for dish in dishes[:limit]
            if DISH_ID.fullmatch(dish.id)
        ],
    }


def _model_catalog(result: dict, tool: str) -> dict:
    if tool == "search_restaurants" and result.get("code") in {"matches", "no_matches"}:
        search = SearchResults.model_validate(result)
        payload: dict = {
            "city": search.city,
            "code": search.code,
            "restaurants": [_model_menu(match.restaurant, match.dishes, 8) for match in search.restaurants[:6]],
            "alternatives": [_model_menu(match.restaurant, match.dishes, 8) for match in search.alternatives[:6]],
        }
        if search.code == "no_matches":
            if search.no_match_reasons:
                payload["no_match_reasons"] = search.no_match_reasons
            if search.message:
                payload["message"] = search.message
        return payload
    if tool == "get_menu" and "restaurant" in result:
        menu = Menu.model_validate(result)
        return _model_menu(menu.restaurant, menu.dishes, 32)
    return {"code": "catalog_unavailable"}
