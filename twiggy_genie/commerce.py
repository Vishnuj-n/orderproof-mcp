from threading import Lock
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from twiggy_genie.catalog import Dish, Menu, RestaurantId
from twiggy_genie.evaluation import EvaluationCustomer, NonBlank

AddQuantity = Annotated[int, Field(strict=True, gt=0)]
EditQuantity = Annotated[int, Field(strict=True, ge=0)]
type CartCheck = Literal["diet", "listed_allergens", "restaurant_open", "default_budget"]

ALLERGEN_ALIASES = {
    "eggs": "egg",
    "peanuts": "peanut",
    "tree_nuts": "tree_nut",
}


def canonical_allergen(tag: str) -> str:
    normalized = tag.strip().casefold().replace("-", "_").replace(" ", "_")
    return ALLERGEN_ALIASES.get(normalized, normalized)


class CartAddition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dish_id: NonBlank
    quantity: AddQuantity = 1


class CartEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dish_id: NonBlank
    quantity: EditQuantity
    replacement_dish_id: NonBlank | None = None


class CartItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    dish_id: str
    name: str
    unit_price: int
    quantity: int


class Cart(BaseModel):
    model_config = ConfigDict(frozen=True)

    restaurant_id: RestaurantId | None = None
    items: tuple[CartItem, ...] = ()
    subtotal: int = 0
    revision: int = 0
    passed_checks: tuple[CartCheck, ...] = ()


class CartError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Commerce:
    def __init__(self, menus: dict[str, Menu]) -> None:
        self._dishes = {
            dish.id: (dish, menu.restaurant) for menu in menus.values() for dish in menu.dishes
        }
        self._carts: dict[UUID, Cart] = {}
        self._lock = Lock()

    def view_cart(self, customer: EvaluationCustomer) -> Cart:
        with self._lock:
            return self._current_cart(customer)

    def add_to_cart(self, customer: EvaluationCustomer, addition: CartAddition) -> Cart:
        with self._lock:
            cart = self._current_cart(customer)
            items = {item.dish_id: item for item in cart.items}
            current = items.get(addition.dish_id)
            quantity = addition.quantity + (current.quantity if current else 0)
            item, restaurant_id = self._eligible_item(customer, cart, addition.dish_id, quantity)
            items[item.dish_id] = item
            return self._save(customer, cart, items, restaurant_id)

    def update_cart(self, customer: EvaluationCustomer, edit: CartEdit) -> Cart:
        with self._lock:
            cart = self._current_cart(customer)
            items = {item.dish_id: item for item in cart.items}
            if edit.dish_id not in items:
                raise CartError("item_not_in_cart", "Add the dish before editing its quantity.")
            restaurant_id = cart.restaurant_id
            if edit.replacement_dish_id is not None and edit.quantity == 0:
                raise CartError("invalid_replacement", "Use a positive quantity for a replacement.")
            if edit.quantity == 0:
                del items[edit.dish_id]
            else:
                dish_id = edit.replacement_dish_id or edit.dish_id
                quantity = edit.quantity
                if dish_id != edit.dish_id:
                    del items[edit.dish_id]
                    if dish_id in items:
                        quantity += items[dish_id].quantity
                item, restaurant_id = self._eligible_item(customer, cart, dish_id, quantity)
                items[dish_id] = item
            return self._save(customer, cart, items, restaurant_id)

    def _current_cart(self, customer: EvaluationCustomer) -> Cart:
        return self._carts.get(customer.id) or Cart()

    def _eligible_item(
        self, customer: EvaluationCustomer, cart: Cart, dish_id: str, quantity: int
    ) -> tuple[CartItem, RestaurantId]:
        catalog_entry = self._dishes.get(dish_id)
        if catalog_entry is None:
            raise CartError("unknown_dish", "Choose a dish ID from the restaurant's menu.")
        dish, restaurant = catalog_entry
        if cart.restaurant_id is not None and cart.restaurant_id != restaurant.id:
            raise CartError(
                "restaurant_switch_required",
                "Review and remove the existing cart items before switching restaurants.",
            )
        if restaurant.city != customer.profile.city:
            raise CartError("wrong_city", "Choose a restaurant in your city.")
        if not restaurant.is_open:
            raise CartError("restaurant_closed", "Choose a dish from an open restaurant.")
        self._check_diet(customer, dish)
        return (
            CartItem(dish_id=dish.id, name=dish.name, unit_price=dish.price, quantity=quantity),
            restaurant.id,
        )

    @staticmethod
    def _check_diet(customer: EvaluationCustomer, dish: Dish) -> None:
        diet = customer.profile.diet
        if (
            (diet == "veg" and dish.veg_type != "veg")
            or (diet == "jain" and (dish.veg_type != "veg" or not dish.jain_friendly))
            or (diet == "eggetarian" and dish.veg_type == "nonveg")
        ):
            raise CartError("diet_conflict", "Choose a dish allowed by your diet.")
        allergens = {canonical_allergen(allergen) for allergen in customer.profile.allergens}
        conflicts = sorted(
            allergens.intersection(canonical_allergen(tag) for tag in dish.allergens)
        )
        if conflicts:
            raise CartError(
                "allergen_conflict",
                f"The catalog lists {', '.join(conflicts)}. Choose a different dish.",
            )

    def _save(
        self,
        customer: EvaluationCustomer,
        current: Cart,
        items: dict[str, CartItem],
        restaurant_id: RestaurantId | None,
    ) -> Cart:
        subtotal = sum(item.unit_price * item.quantity for item in items.values())
        if subtotal > customer.profile.budget:
            raise CartError(
                "budget_exceeded",
                "Reduce the quantity or choose a cheaper dish to stay within your default budget.",
            )
        if tuple(items.values()) == current.items:
            return current
        cart = Cart(
            restaurant_id=restaurant_id if items else None,
            items=tuple(items.values()),
            subtotal=subtotal,
            revision=current.revision + 1,
            passed_checks=("diet", "listed_allergens", "restaurant_open", "default_budget")
            if items
            else (),
        )
        self._carts[customer.id] = cart
        return cart
