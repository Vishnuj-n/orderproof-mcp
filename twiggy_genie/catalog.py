from collections import defaultdict
from pathlib import Path
from re import findall, split
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from twiggy_genie.delivery import Coordinates, travel_minutes
from twiggy_genie.evaluation import Diet, EvaluationCustomer, NonBlank

RestaurantId = Annotated[str, StringConstraints(pattern=r"^R[0-9]{3}$")]
MaximumPrice = Annotated[int, Field(ge=0, description="Per-dish price ceiling in rupees")]
MinimumRating = Annotated[float, Field(ge=0, le=5, description="Restaurant rating floor")]
MaximumEta = Annotated[int, Field(ge=0, description="Delivery estimate ceiling in minutes")]
SearchQuantity = Annotated[int, Field(gt=0, description="Servings to fit in the remaining cart budget")]
MinimumSpice = Annotated[int, Field(ge=0, description="Minimum catalog spice level")]

ALLERGEN_ALIASES = {
    "eggs": "egg",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "ground_nut": "peanut",
    "ground_nuts": "peanut",
    "tree_nuts": "tree_nut",
    "milk": "dairy",
    "milk_products": "dairy",
    "dairy_products": "dairy",
    "cow_milk": "dairy",
    "cow's_milk": "dairy",
    "casein": "dairy",
    "whey": "dairy",
    "soya": "soy",
    "soybean": "soy",
    "soybeans": "soy",
}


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
    message: str | None = None


def _words(text: str) -> set[str]:
    return set(findall(r"\w+", text.casefold()))


def _category_words(text: str) -> set[str]:
    return {_CATEGORY_ALIASES.get(word, word) for word in _words(text)}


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


def canonical_allergen(tag: str) -> str:
    normalized = "_".join(split(r"[\s_-]+", tag.strip().casefold()))
    return ALLERGEN_ALIASES.get(normalized, normalized)


def listed_allergen_conflicts(allergens: set[str], dish: Dish) -> set[str]:
    return allergens.intersection(canonical_allergen(tag) for tag in dish.allergens)


def search_menus(
    menus: dict[str, Menu],
    customer: EvaluationCustomer,
    filters: RestaurantSearch,
    destination: str,
    *,
    budget_limit: int,
) -> SearchResults:
    city = customer.profile.city
    coordinates = customer.coordinates_for(destination)
    allergens = {canonical_allergen(tag) for tag in customer.profile.allergens}
    query = _category_words(filters.query or "")
    cuisine = _category_words(filters.cuisine or "")
    max_price = budget_limit
    if filters.max_price is not None:
        max_price = min(max_price, filters.max_price)
    restaurants: list[RestaurantMatch] = []
    alternatives: list[tuple[tuple[int, bool, int, bool, int], Restaurant, DishEstimate]] = []
    for menu in menus.values():
        restaurant = menu.restaurant
        if restaurant.city != city or not restaurant.is_open:
            continue
        if filters.min_rating is not None and restaurant.rating < filters.min_rating:
            continue
        travel = restaurant.delivery_travel_minutes(coordinates)
        cuisine_words = _category_words(restaurant.cuisine)
        cuisine_matches = not cuisine or cuisine_words == cuisine
        restaurant_words = _category_words(f"{restaurant.id} {restaurant.name}") | cuisine_words
        matches: list[DishEstimate] = []
        for dish in menu.dishes:
            if filters.min_spice_level is not None and dish.spice_level < filters.min_spice_level:
                continue
            if dish.price > max_price or not allows_diet(customer.profile.diet, dish):
                continue
            if filters.diet is not None and not allows_diet(filters.diet, dish):
                continue
            if listed_allergen_conflicts(allergens, dish):
                continue
            eta = dish.prep_minutes + travel if travel is not None else None
            if filters.max_eta_minutes is not None and (
                eta is None or eta > filters.max_eta_minutes
            ):
                continue
            estimate = DishEstimate(**dish.model_dump(), eta_minutes=eta)
            dish_words = _category_words(f"{dish.id} {dish.name}")
            if cuisine_matches and (query <= (dish_words | cuisine_words) or query <= restaurant_words):
                matches.append(estimate)
            else:
                rank = (
                    -len(query & dish_words),
                    not cuisine_matches,
                    dish.price,
                    eta is None,
                    eta or 0,
                )
                alternatives.append((rank, restaurant, estimate))
        if matches:
            restaurants.append(RestaurantMatch(restaurant=restaurant, dishes=matches))

    if restaurants:
        return SearchResults(city=city, code="matches", restaurants=restaurants)

    alternatives.sort(key=lambda option: option[0])
    alternative_menus: dict[str, RestaurantMatch] = {}
    for _, restaurant, dish in alternatives[:5]:
        if restaurant.id not in alternative_menus:
            alternative_menus[restaurant.id] = RestaurantMatch(restaurant=restaurant, dishes=[])
        alternative_menus[restaurant.id].dishes.append(dish)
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

    return {
        restaurant.id: Menu(restaurant=restaurant, dishes=by_restaurant[restaurant.id])
        for restaurant in restaurants
    }
