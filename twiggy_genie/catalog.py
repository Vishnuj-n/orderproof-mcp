from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from re import findall
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints, TypeAdapter

from twiggy_genie.delivery import Coordinates, travel_minutes
from twiggy_genie.domain import Diet, NonBlank, canonical_allergen, expand_allergen
from twiggy_genie.evaluation import EvaluationCustomer, EvaluationProfile

__all__ = ["listed_allergen_conflicts"]

RestaurantId = Annotated[str, StringConstraints(pattern=r"^R[0-9]{3}$")]
MaximumPrice = Annotated[int, Field(ge=0, description="Per-dish price ceiling in rupees")]
MinimumRating = Annotated[float, Field(ge=0, le=5, description="Restaurant rating floor")]
MaximumEta = Annotated[int, Field(ge=0, description="Delivery estimate ceiling in minutes")]
SearchQuantity = Annotated[int, Field(gt=0, description="Servings to fit in the remaining cart budget")]
MinimumSpice = Annotated[int, Field(ge=0, description="Minimum catalog spice level")]


class Restaurant(BaseModel):
    id: RestaurantId
    name: str
    city: str
    cuisine: str
    rating: float
    is_open: bool
    lat: float | None = Field(default=None, ge=-90, le=90, exclude=True)
    lng: float | None = Field(default=None, ge=-180, le=180, exclude=True)

    def delivery_travel_minutes(self, destination: Coordinates | None) -> int | None:
        if destination is None or self.lat is None or self.lng is None:
            return None
        return travel_minutes(Coordinates(lat=self.lat, lng=self.lng), destination)


class Dish(BaseModel):
    id: str
    restaurant_id: RestaurantId
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float


class Menu(BaseModel):
    restaurant: Restaurant
    dishes: list[Dish]
    _cuisine_words: frozenset[str] | None = PrivateAttr(default=None)
    _restaurant_words: frozenset[str] | None = PrivateAttr(default=None)
    _dish_words: dict[str, frozenset[str]] | None = PrivateAttr(default=None)

    def _build_search_index(
        self,
    ) -> tuple[frozenset[str], frozenset[str], dict[str, frozenset[str]]]:
        cuisine_words = frozenset(_category_words(self.restaurant.cuisine))
        restaurant_words = (
            frozenset(_category_words(f"{self.restaurant.id} {self.restaurant.name}"))
            | cuisine_words
        )
        dish_words = {
            dish.id: frozenset(_category_words(f"{dish.id} {dish.name}"))
            for dish in self.dishes
        }
        self._cuisine_words = cuisine_words
        self._restaurant_words = restaurant_words
        self._dish_words = dish_words
        return cuisine_words, restaurant_words, dish_words

    def _search_index(
        self,
    ) -> tuple[frozenset[str], frozenset[str], dict[str, frozenset[str]]]:
        if (
            self._cuisine_words is None
            or self._restaurant_words is None
            or self._dish_words is None
        ):
            return self._build_search_index()
        return self._cuisine_words, self._restaurant_words, self._dish_words


class RestaurantSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: NonBlank | None = None
    cuisine: NonBlank | None = None
    diet: Diet | None = None
    max_price: MaximumPrice | None = None
    min_rating: MinimumRating | None = None
    max_eta_minutes: MaximumEta | None = None
    quantity: SearchQuantity | None = None
    min_spice_level: MinimumSpice | None = None


class DishEstimate(Dish):
    eta_minutes: int | None


class RestaurantMatch(BaseModel):
    restaurant: Restaurant
    dishes: list[DishEstimate]


class SearchResults(BaseModel):
    city: str
    code: Literal["matches", "no_matches"]
    restaurants: list[RestaurantMatch]
    alternatives: list[RestaurantMatch] = Field(default_factory=list)
    no_match_reasons: dict[str, int] = Field(default_factory=dict)
    message: str | None = None


def _words(text: str) -> set[str]:
    return set(findall(r"\w+", text.casefold()))


def _category_words(text: str) -> set[str]:
    return {_CATEGORY_ALIASES.get(word, word) for word in _words(text)}


def _fuzzy_overlap(query: set[str], candidates: set[str]) -> float:
    score = 0.0
    for word in query:
        best = max(
            (SequenceMatcher(None, word, candidate).ratio() for candidate in candidates),
            default=0.0,
        )
        if best >= 0.7:
            score += best
    return score


_CATEGORY_ALIASES = {"dessert": "desserts", "sweet": "desserts", "sweets": "desserts"}


def menu_for_query(menu: Menu, query: str | None) -> Menu:
    if query is None:
        return menu
    words = _words(query)
    return Menu(
        restaurant=menu.restaurant,
        dishes=[dish for dish in menu.dishes if words <= _words(f"{dish.id} {dish.name}")],
    )


def allows_diet(diet: Diet, dish: Dish) -> bool:
    match diet:
        case "veg":
            return dish.veg_type == "veg"
        case "jain":
            return dish.veg_type == "veg" and dish.jain_friendly
        case "eggetarian":
            return dish.veg_type != "nonveg"
        case "nonveg":
            return True


def listed_allergen_conflicts(allergens: set[str], dish: Dish) -> set[str]:
    customer_allergens: set[str] = set()
    for tag in allergens:
        customer_allergens.update(expand_allergen(tag))
    dish_allergens: set[str] = set()
    for tag in dish.allergens:
        dish_allergens.update(expand_allergen(tag))
    return customer_allergens.intersection(dish_allergens)


@dataclass(frozen=True)
class DishEligibility:
    """Outcome of checking a dish and its restaurant against a customer profile."""

    city_ok: bool
    open_ok: bool
    diet_ok: bool
    allergen_conflicts: tuple[str, ...]

    @property
    def restaurant_open_ok(self) -> bool:
        return self.city_ok and self.open_ok

    @property
    def allergen_ok(self) -> bool:
        return not self.allergen_conflicts

    @property
    def is_eligible(self) -> bool:
        return self.city_ok and self.open_ok and self.diet_ok and not self.allergen_conflicts

    @property
    def first_refusal(self) -> tuple[str, str] | None:
        if not self.city_ok:
            return ("wrong_city", "Choose a restaurant in your city.")
        if not self.open_ok:
            return ("restaurant_closed", "Choose a dish from an open restaurant.")
        if not self.diet_ok:
            return ("diet_conflict", "Choose a dish allowed by your diet.")
        if self.allergen_conflicts:
            return (
                "allergen_conflict",
                f"The catalog lists {', '.join(self.allergen_conflicts)}. Choose a different dish.",
            )
        return None


def evaluate_dish_eligibility(
    profile: EvaluationProfile,
    restaurant: Restaurant,
    dish: Dish,
    *,
    canonical_allergens: set[str] | None = None,
) -> DishEligibility:
    """Evaluate restaurant city/open status, diet, and listed allergens for a dish."""
    allergens = (
        canonical_allergens
        if canonical_allergens is not None
        else {canonical_allergen(tag) for tag in profile.allergens}
    )
    return DishEligibility(
        city_ok=restaurant.city == profile.city,
        open_ok=restaurant.is_open,
        diet_ok=allows_diet(profile.diet, dish),
        allergen_conflicts=tuple(sorted(listed_allergen_conflicts(allergens, dish))),
    )


def search_menus(
    menus: dict[str, Menu],
    customer: EvaluationCustomer,
    filters: RestaurantSearch,
    destination: str,
    *,
    budget_limit: int,
    extra_allergens: Iterable[str] = (),
) -> SearchResults:
    city = customer.profile.city
    coordinates = customer.coordinates_for(destination)
    allergens = {canonical_allergen(tag) for tag in (*customer.profile.allergens, *extra_allergens)}
    query = _category_words(filters.query or "")
    cuisine = _category_words(filters.cuisine or "")
    max_price = budget_limit
    if filters.max_price is not None:
        max_price = min(max_price, filters.max_price)
    restaurants: list[RestaurantMatch] = []
    alternatives: list[tuple[tuple[int, float, bool, int, bool, int], Restaurant, Dish, int | None]] = []
    no_match_reasons: dict[str, int] = defaultdict(int)
    for menu in menus.values():
        restaurant = menu.restaurant
        if restaurant.city != city:
            continue
        cuisine_words, restaurant_words, dish_words_by_id = menu._search_index()
        cuisine_matches = not cuisine or cuisine_words == cuisine
        travel = restaurant.delivery_travel_minutes(coordinates)
        rating_ok = filters.min_rating is None or restaurant.rating >= filters.min_rating
        if not restaurant.is_open or not rating_ok:
            if cuisine_matches and query:
                for dish in menu.dishes:
                    dish_words = dish_words_by_id.get(dish.id)
                    if dish_words is None:
                        dish_words = frozenset(_category_words(f"{dish.id} {dish.name}"))
                    if query <= restaurant_words or all(
                        word in dish_words or word in cuisine_words for word in query
                    ):
                        reason = "restaurant_closed" if not restaurant.is_open else "rating_below_min"
                        no_match_reasons[reason] += 1
            continue
        if not cuisine_matches and restaurants:
            continue
        matches: list[DishEstimate] = []
        for dish in menu.dishes:
            dish_words = dish_words_by_id.get(dish.id)
            if dish_words is None:
                dish_words = frozenset(_category_words(f"{dish.id} {dish.name}"))
            query_matches = cuisine_matches and (
                query <= restaurant_words
                or all(word in dish_words or word in cuisine_words for word in query)
            )
            eligibility = evaluate_dish_eligibility(
                customer.profile, restaurant, dish, canonical_allergens=allergens
            )
            if not eligibility.is_eligible or (
                filters.diet is not None and not allows_diet(filters.diet, dish)
            ):
                if query_matches:
                    no_match_reasons["diet_or_allergen"] += 1
                continue
            if dish.price > max_price:
                if query_matches:
                    no_match_reasons["over_budget_for_quantity"] += 1
                continue
            eta = dish.prep_minutes + travel if travel is not None else None
            if filters.max_eta_minutes is not None and (
                eta is None or eta > filters.max_eta_minutes
            ):
                if query_matches:
                    no_match_reasons["eta_exceeded"] += 1
                continue
            if filters.min_spice_level is not None and dish.spice_level < filters.min_spice_level:
                if query_matches:
                    no_match_reasons["spice_below_min"] += 1
                continue
            if query_matches:
                matches.append(DishEstimate(**dish.model_dump(), eta_minutes=eta))
                if alternatives:
                    alternatives.clear()
            elif not restaurants and not matches:
                rank = (
                    -len(query & dish_words),
                    -round(_fuzzy_overlap(query, dish_words), 2),
                    not cuisine_matches,
                    dish.price,
                    eta is None,
                    eta or 0,
                )
                alternatives.append((rank, restaurant, dish, eta))
        if matches:
            restaurants.append(RestaurantMatch(restaurant=restaurant, dishes=matches))

    if restaurants:
        return SearchResults(city=city, code="matches", restaurants=restaurants)

    reasons = dict(no_match_reasons)
    if not reasons and query:
        reasons["not_in_city"] = 1
    alternatives.sort(key=lambda option: option[0])
    alternative_menus: dict[str, RestaurantMatch] = {}
    for _, restaurant, dish, eta in alternatives[:5]:
        if restaurant.id not in alternative_menus:
            alternative_menus[restaurant.id] = RestaurantMatch(restaurant=restaurant, dishes=[])
        alternative_menus[restaurant.id].dishes.append(
            DishEstimate(**dish.model_dump(), eta_minutes=eta)
        )
    message = f"No matching dishes in {city}."
    if alternatives:
        message += " Review these local options and ask before substituting."
    if filters.max_eta_minutes is not None and coordinates is None:
        message += " A known delivery location is required to apply the time limit."
    return SearchResults(
        city=city,
        code="no_matches",
        restaurants=[],
        alternatives=list(alternative_menus.values()),
        no_match_reasons=reasons,
        message=message,
    )


def load_menus(directory: Path) -> dict[str, Menu]:
    try:
        restaurants = TypeAdapter(list[Restaurant]).validate_json(
            (directory / "restaurants.json").read_bytes()
        )
        dishes = TypeAdapter(list[Dish]).validate_json((directory / "dishes.json").read_bytes())
    except FileNotFoundError as error:
        raise RuntimeError(
            f"Catalog JSON is missing from {directory}. See README.md for dataset setup."
        ) from error

    by_restaurant: dict[str, list[Dish]] = defaultdict(list)
    for dish in dishes:
        by_restaurant[dish.restaurant_id].append(dish)

    menus = {
        restaurant.id: Menu(restaurant=restaurant, dishes=by_restaurant[restaurant.id])
        for restaurant in restaurants
    }
    for menu in menus.values():
        menu._build_search_index()
    return menus
