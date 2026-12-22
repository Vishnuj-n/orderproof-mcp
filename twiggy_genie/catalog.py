from collections import defaultdict
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints, TypeAdapter

RestaurantId = Annotated[str, StringConstraints(pattern=r"^R[0-9]{3}$")]


class Restaurant(BaseModel):
    id: RestaurantId
    name: str
    city: str
    cuisine: str
    rating: float
    is_open: bool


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
