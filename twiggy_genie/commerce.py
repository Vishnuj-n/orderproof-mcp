from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from threading import Lock
from time import monotonic, time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, field_validator

from twiggy_genie.catalog import (
    Dish,
    Menu,
    Restaurant,
    RestaurantId,
    RestaurantSearch,
    SearchResults,
    evaluate_dish_eligibility,
    menu_for_query,
    search_menus,
)
from twiggy_genie.database import Database
from twiggy_genie.domain import NonBlank, canonical_allergen
from twiggy_genie.evaluation import EvaluationCustomer, EvaluationProfile

AddQuantity = Annotated[int, Field(strict=True, gt=0)]
EditQuantity = Annotated[int, Field(strict=True, ge=0)]
OrderLimit = Annotated[int, Field(strict=True, ge=0)]
type CartCheck = Literal["diet", "listed_allergens", "restaurant_open", "default_budget", "approved_budget"]
type OrderStatus = Literal[
    "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
]

DELIVERY_STAGES: tuple[tuple[int, OrderStatus], ...] = (
    (180, "DELIVERED"),
    (120, "OUT_FOR_DELIVERY"),
    (60, "PREPARING"),
    (30, "ACCEPTED"),
)

CONFIRMATION_LIFETIME = timedelta(minutes=5)
CONFIRMATION_RETENTION = timedelta(hours=1)
HIGH_VALUE_THRESHOLD = 2000
BUDGET_EXCEEDED_MESSAGE = (
    "Reduce the total or explicitly approve a higher budget for this order."
)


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


class CheckoutSettingsEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    destination: NonBlank | None = None
    order_limit: OrderLimit | None = None
    approved_budget: OrderLimit | None = None
    excluded_allergens: tuple[NonBlank, ...] | None = None
    expected_cart_revision: Annotated[int, Field(strict=True, ge=0)] | None = None

    @field_validator("destination")
    @classmethod
    def require_destination(cls, destination: str | None) -> str:
        if destination is None:
            raise ValueError("Supply a delivery destination or omit this field.")
        return destination


class CheckoutSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    destination: str
    order_limit: int | None = None
    approved_budget: int | None = None
    excluded_allergens: tuple[str, ...] = ()

    def budget_for(self, customer: EvaluationCustomer) -> int:
        return max(customer.profile.budget, self.approved_budget or 0)


class CartStatus(BaseModel):
    cart: Cart
    checkout: CheckoutSettings
    checkout_revision: int


@dataclass(frozen=True)
class CheckoutState:
    settings: CheckoutSettings
    revision: int = 0
    destination_overridden: bool = False
    budget_approved_for: EvaluationProfile | None = None

    def clear_budget_approval(self) -> "CheckoutState":
        return replace(
            self, settings=self.settings.model_copy(update={"approved_budget": None}),
            revision=self.revision + 1, budget_approved_for=None,
        )


class OrderSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    restaurant_id: RestaurantId
    cart_revision: int
    checkout_revision: int
    items: tuple[CartItem, ...]
    total: int
    destination: str
    eta_minutes: int | None = None
    approved_budget: int | None = None
    order_limit: int | None

    @property
    def is_high_value(self) -> bool:
        return self.total > HIGH_VALUE_THRESHOLD


class CheckoutChallenge(BaseModel):
    model_config = ConfigDict(frozen=True)

    confirmation_id: str
    expires_at: datetime
    summary: OrderSummary


class OrderPreview(CheckoutChallenge):
    requires_additional_approval: bool


class PlaceOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_id: NonBlank


class AdditionalApprovalRequired(CheckoutChallenge):
    kind: Literal["additional_approval_required"] = "additional_approval_required"


class PlacedOrder(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["placed"] = "placed"
    status: OrderStatus = "PLACED"
    order_id: UUID
    placed_at: datetime
    summary: OrderSummary


class Placement(BaseModel):
    result: PlacedOrder | AdditionalApprovalRequired = Field(discriminator="kind")


@dataclass(frozen=True)
class Delivery:
    order: PlacedOrder
    started_at: float


@dataclass
class Confirmation:
    challenge: CheckoutChallenge
    profile: EvaluationProfile
    settings_revision: int
    is_second_approval: bool
    state: Literal["pending", "used", "stale"] = "pending"


class CustomerCommerce(BaseModel):
    cart: Cart = Field(default_factory=Cart)
    checkout: CheckoutState | None = None
    confirmations: dict[str, Confirmation] = Field(default_factory=dict)
    orders: dict[UUID, Delivery] = Field(default_factory=dict)


class CartError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Commerce:
    def __init__(
        self,
        menus: dict[str, Menu],
        *,
        clock: Callable[[], datetime] | None = None,
        delivery_clock: Callable[[], float] = monotonic,
        database: Database | None = None,
    ) -> None:
        self._menus = menus
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._delivery_clock = delivery_clock
        self._database = database
        if database is not None and delivery_clock is monotonic:
            # Anchor monotonically advancing delivery time to an epoch that survives a restart.
            epoch_offset = time() - monotonic()
            self._delivery_clock = lambda: epoch_offset + monotonic()
        self._customers: dict[UUID, CustomerCommerce] = {}
        self._lock = Lock()

    @contextmanager
    def _state(self, owner: UUID, *, write: bool = False) -> Iterator[CustomerCommerce]:
        if self._database is None:
            with self._lock:
                state = self._customers.get(owner)
                if state is None:
                    state = CustomerCommerce()
                    if write:
                        self._customers[owner] = state
                yield state
            return

        with self._database.transaction() as connection:
            if write:
                connection.execute(
                    "INSERT INTO twiggy_private.commerce_state (customer_id, state) "
                    "VALUES (%s, '{}'::jsonb) ON CONFLICT DO NOTHING",
                    (owner,),
                )
            query = "SELECT state FROM twiggy_private.commerce_state WHERE customer_id = %s"
            row = connection.execute(query + " FOR UPDATE" if write else query, (owner,)).fetchone()
            state = CustomerCommerce.model_validate(row[0]) if row else CustomerCommerce()
            original = state.model_dump(mode="json") if write else None
            yield state
            if write:
                updated = state.model_dump(mode="json")
                if updated != original:
                    connection.execute(
                        "UPDATE twiggy_private.commerce_state SET state = %s WHERE customer_id = %s",
                        (Jsonb(updated), owner),
                    )

    def get_menu(self, restaurant_id: str, query: str | None = None) -> Menu:
        menu = self._menus.get(restaurant_id)
        if menu is None:
            raise CartError("unknown_restaurant", f"Unknown restaurant ID: {restaurant_id}")
        return menu_for_query(menu, query)

    def search_restaurants(
        self, customer: EvaluationCustomer, filters: RestaurantSearch
    ) -> SearchResults:
        with self._state(customer.id) as state:
            settings = self._current_checkout(customer, state).settings
            subtotal = state.cart.subtotal
        limit = settings.budget_for(customer)
        if settings.order_limit is not None:
            limit = min(limit, settings.order_limit)
        if filters.quantity is not None:
            limit = (limit - subtotal) // filters.quantity
        return search_menus(
            self._menus,
            customer,
            filters,
            settings.destination,
            budget_limit=limit,
            extra_allergens=settings.excluded_allergens,
        )

    def view_cart(self, customer: EvaluationCustomer) -> Cart:
        with self._state(customer.id) as state:
            return state.cart

    def cart_status(self, customer: EvaluationCustomer) -> CartStatus:
        with self._state(customer.id) as state:
            checkout = self._current_checkout(customer, state)
            return CartStatus(
                cart=state.cart, checkout=checkout.settings,
                checkout_revision=checkout.revision,
            )

    def profile_changed(self, customer: EvaluationCustomer) -> None:
        with self._state(customer.id, write=True) as state:
            checkout = self._current_checkout(customer, state)
            checkout = checkout.clear_budget_approval()
            state.checkout = checkout
            cart = state.cart
            if not cart.items:
                return
            new_checks = self._passed_checks(customer, checkout.settings, cart.items, cart.subtotal)
            if new_checks != cart.passed_checks:
                state.cart = cart.model_copy(
                    update={"passed_checks": new_checks, "revision": cart.revision + 1}
                )

    def add_to_cart(self, customer: EvaluationCustomer, addition: CartAddition) -> Cart:
        with self._state(customer.id, write=True) as state:
            cart = state.cart
            items = {item.dish_id: item for item in cart.items}
            current = items.get(addition.dish_id)
            quantity = addition.quantity + (current.quantity if current else 0)
            settings = self._current_checkout(customer, state).settings
            item, restaurant_id = self._eligible_item(
                customer, cart, settings, addition.dish_id, quantity
            )
            items[item.dish_id] = item
            return self._save(customer, state, items, restaurant_id)

    def update_cart(self, customer: EvaluationCustomer, edit: CartEdit) -> Cart:
        with self._state(customer.id, write=True) as state:
            cart = state.cart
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
                settings = self._current_checkout(customer, state).settings
                item, restaurant_id = self._eligible_item(
                    customer, cart, settings, dish_id, quantity
                )
                items[dish_id] = item
            return self._save(customer, state, items, restaurant_id)

    def update_checkout_settings(
        self, customer: EvaluationCustomer, edit: CheckoutSettingsEdit
    ) -> CheckoutSettings:
        with self._state(customer.id, write=True) as state:
            current = self._current_checkout(customer, state)
            if edit.expected_cart_revision is not None and edit.expected_cart_revision != state.cart.revision:
                raise CartError("cart_changed", "Review your current cart before changing its budget.")
            changes = edit.model_dump(exclude_unset=True, exclude={"expected_cart_revision"})
            if edit.approved_budget is not None and edit.approved_budget <= customer.profile.budget:
                raise CartError("invalid_budget_approval", "Enter an amount above your saved budget.")
            if "excluded_allergens" in changes and changes["excluded_allergens"] is not None:
                changes["excluded_allergens"] = tuple(
                    sorted({canonical_allergen(tag) for tag in changes["excluded_allergens"]})
                )
            settings = current.settings.model_copy(update=changes)
            overridden = current.destination_overridden
            if "destination" in changes:
                overridden = settings.destination != customer.address
            if settings != current.settings or overridden != current.destination_overridden:
                state.checkout = CheckoutState(
                    settings, current.revision + 1, overridden,
                    customer.profile if settings.approved_budget is not None else None,
                )
                if settings.excluded_allergens != current.settings.excluded_allergens and state.cart.items:
                    new_checks = self._passed_checks(
                        customer, settings, state.cart.items, state.cart.subtotal
                    )
                    if new_checks != state.cart.passed_checks:
                        state.cart = state.cart.model_copy(
                            update={"passed_checks": new_checks, "revision": state.cart.revision + 1}
                        )
            return settings

    def preview_order(self, customer: EvaluationCustomer) -> OrderPreview:
        with self._state(customer.id, write=True) as state:
            checkout = self._current_checkout(customer, state)
            summary = self._order_summary(customer, state.cart, checkout)
            self._check_budget(customer, checkout.settings, summary.total)
            now = self._clock()
            preview = OrderPreview(
                confirmation_id=token_urlsafe(32),
                expires_at=now + CONFIRMATION_LIFETIME,
                summary=summary,
                requires_additional_approval=summary.is_high_value,
            )
            state.confirmations[preview.confirmation_id] = Confirmation(
                preview, customer.profile, checkout.revision, is_second_approval=False
            )
            self._prune_confirmations(state, now)
            return preview

    def place_order(self, customer: EvaluationCustomer, confirmation_id: str) -> Placement:
        stale_refusal: CartError | None = None
        with self._state(customer.id, write=True) as state:
            confirmation = state.confirmations.get(confirmation_id)
            if confirmation is None:
                raise CartError("invalid_confirmation", "Request an order preview first.")
            if confirmation.state == "used":
                raise CartError("confirmation_used", "This approval has already been used.")
            now = self._clock()
            if now >= confirmation.challenge.expires_at:
                raise CartError("confirmation_expired", "Review a fresh order preview.")

            cart = state.cart
            checkout = self._current_checkout(customer, state)
            approved = confirmation.challenge.summary
            stale_refusal = self._stale_preview_error(
                customer, confirmation, cart, checkout, approved
            )
            if stale_refusal is not None:
                # Commit the stale state inside _state, then raise outside so both adapters match.
                confirmation.state = "stale"
                self._prune_confirmations(state, now)
            else:
                self._check_budget(customer, checkout.settings, approved.total)

                if approved.is_high_value and not confirmation.is_second_approval:
                    challenge = AdditionalApprovalRequired(
                        confirmation_id=token_urlsafe(32),
                        expires_at=now + CONFIRMATION_LIFETIME,
                        summary=approved,
                    )
                    state.confirmations[challenge.confirmation_id] = Confirmation(
                        challenge, customer.profile, checkout.revision, is_second_approval=True
                    )
                    confirmation.state = "used"
                    self._prune_confirmations(state, now)
                    return Placement(result=challenge)

                order = PlacedOrder(order_id=uuid4(), placed_at=now, summary=approved)
                state.orders[order.order_id] = Delivery(order, self._delivery_clock())
                state.cart = Cart(revision=cart.revision + 1)
                if checkout.settings.approved_budget is not None:
                    checkout = checkout.clear_budget_approval()
                if checkout.settings.excluded_allergens:
                    checkout = replace(
                        checkout,
                        settings=checkout.settings.model_copy(update={"excluded_allergens": ()}),
                        revision=checkout.revision + 1,
                    )
                state.checkout = checkout
                confirmation.state = "used"
                self._prune_confirmations(state, now)
                return Placement(result=order)
        raise stale_refusal

    def list_orders(self, customer: EvaluationCustomer) -> list[PlacedOrder]:
        with self._state(customer.id) as state:
            now = self._delivery_clock()
            return [
                self._order_at(delivery, now)
                for delivery in sorted(state.orders.values(), key=lambda record: record.order.placed_at)
            ]

    def track_order(self, customer: EvaluationCustomer, order_id: UUID) -> PlacedOrder:
        with self._state(customer.id) as state:
            delivery = self._owned_delivery(state, order_id)
            return self._order_at(delivery, self._delivery_clock())

    def cancel_order(self, customer: EvaluationCustomer, order_id: UUID) -> PlacedOrder:
        with self._state(customer.id, write=True) as state:
            delivery = self._owned_delivery(state, order_id)
            current = self._order_at(delivery, self._delivery_clock())
            if current.status == "CANCELLED":
                return current
            if current.status not in ("PLACED", "ACCEPTED"):
                raise CartError(
                    "cancellation_unavailable", "Cancellation closes when preparation begins."
                )
            cancelled = current.model_copy(update={"status": "CANCELLED"})
            state.orders[order_id] = replace(delivery, order=cancelled)
            return cancelled

    @staticmethod
    def _prune_confirmations(state: CustomerCommerce, now: datetime) -> None:
        cutoff = now - CONFIRMATION_RETENTION
        expired = [
            confirmation_id
            for confirmation_id, confirmation in state.confirmations.items()
            if confirmation.challenge.expires_at <= cutoff
        ]
        for confirmation_id in expired:
            del state.confirmations[confirmation_id]

    @staticmethod
    def _owned_delivery(state: CustomerCommerce, order_id: UUID) -> Delivery:
        delivery = state.orders.get(order_id)
        if delivery is None:
            raise CartError("unknown_order", "Order not found.")
        return delivery

    @staticmethod
    def _order_at(delivery: Delivery, now: float) -> PlacedOrder:
        order = delivery.order
        if order.status == "CANCELLED":
            return order
        elapsed = now - delivery.started_at
        for seconds, status in DELIVERY_STAGES:
            if elapsed >= seconds:
                return order.model_copy(update={"status": status})
        return order

    @staticmethod
    def _current_checkout(customer: EvaluationCustomer, state: CustomerCommerce) -> CheckoutState:
        current = state.checkout
        if current is None:
            return CheckoutState(CheckoutSettings(destination=customer.address))
        if current.settings.approved_budget is not None and current.budget_approved_for != customer.profile:
            current = current.clear_budget_approval()
        if not current.destination_overridden and current.settings.destination != customer.address:
            return replace(current, settings=current.settings.model_copy(update={"destination": customer.address}))
        return current

    def _order_summary(
        self, customer: EvaluationCustomer, cart: Cart, checkout: CheckoutState
    ) -> OrderSummary:
        settings = checkout.settings
        if cart.restaurant_id is None or not cart.items:
            raise CartError("empty_cart", "Add a dish before requesting an order preview.")
        menu = self._menus.get(cart.restaurant_id)
        if menu is None or menu.restaurant.id != cart.restaurant_id:
            raise CartError("restaurant_unavailable", "Choose another restaurant.")
        items: list[CartItem] = []
        prep_minutes = 0
        for item in cart.items:
            dish, restaurant = self._find_dish(item.dish_id, (menu,))
            items.append(self._checked_item(customer, settings, restaurant, dish, item.quantity))
            prep_minutes = max(prep_minutes, dish.prep_minutes)
        travel = menu.restaurant.delivery_travel_minutes(
            customer.coordinates_for(settings.destination)
        )
        return OrderSummary(
            restaurant_id=cart.restaurant_id,
            cart_revision=cart.revision,
            checkout_revision=checkout.revision,
            items=tuple(items),
            total=sum(item.unit_price * item.quantity for item in items),
            destination=settings.destination,
            eta_minutes=prep_minutes + travel if travel is not None else None,
            order_limit=settings.order_limit,
            approved_budget=settings.approved_budget,
        )

    @staticmethod
    def _check_budget(customer: EvaluationCustomer, settings: CheckoutSettings, total: int) -> None:
        if settings.order_limit is not None and total > settings.order_limit:
            raise CartError("order_limit_exceeded", "Reduce the total or change your order limit.")
        if total > settings.budget_for(customer):
            raise CartError("budget_exceeded", BUDGET_EXCEEDED_MESSAGE)

    def _eligible_item(
        self,
        customer: EvaluationCustomer,
        cart: Cart,
        settings: CheckoutSettings,
        dish_id: str,
        quantity: int,
    ) -> tuple[CartItem, RestaurantId]:
        dish, restaurant = self._find_dish(dish_id, self._menus.values())
        if cart.restaurant_id is not None and cart.restaurant_id != restaurant.id:
            raise CartError(
                "restaurant_switch_required",
                "Review and remove the existing cart items before switching restaurants.",
            )
        return self._checked_item(customer, settings, restaurant, dish, quantity), restaurant.id

    @staticmethod
    def _find_dish(dish_id: str, menus: Iterable[Menu]) -> tuple[Dish, Restaurant]:
        for menu in menus:
            for dish in menu.dishes:
                if dish.id == dish_id and dish.restaurant_id == menu.restaurant.id:
                    return dish, menu.restaurant
        raise CartError("unknown_dish", "Choose a dish ID from the restaurant's menu.")

    def _stale_preview_error(
        self,
        customer: EvaluationCustomer,
        confirmation: Confirmation,
        cart: Cart,
        checkout: CheckoutState,
        approved: OrderSummary,
    ) -> CartError | None:
        stale = CartError("stale_preview", "The proposed order changed. Review a fresh preview.")
        if (
            confirmation.state == "stale"
            or confirmation.profile != customer.profile
            or cart.revision != approved.cart_revision
            or checkout.revision != confirmation.settings_revision
        ):
            return stale
        try:
            summary = self._order_summary(customer, cart, checkout)
        except CartError as error:
            stale.__cause__ = error
            return stale
        if summary != approved:
            return stale
        return None

    @staticmethod
    def _effective_allergens(
        customer: EvaluationCustomer, settings: CheckoutSettings
    ) -> set[str]:
        return {
            canonical_allergen(tag)
            for tag in (*customer.profile.allergens, *settings.excluded_allergens)
        }

    @classmethod
    def _checked_item(
        cls,
        customer: EvaluationCustomer,
        settings: CheckoutSettings,
        restaurant: Restaurant,
        dish: Dish,
        quantity: int,
    ) -> CartItem:
        refusal = evaluate_dish_eligibility(
            customer.profile,
            restaurant,
            dish,
            canonical_allergens=cls._effective_allergens(customer, settings),
        ).first_refusal
        if refusal is not None:
            raise CartError(*refusal)
        return CartItem(dish_id=dish.id, name=dish.name, unit_price=dish.price, quantity=quantity)

    def _passed_checks(
        self,
        customer: EvaluationCustomer,
        settings: CheckoutSettings,
        items: Iterable[CartItem],
        subtotal: int,
        *,
        raise_on_budget: bool = False,
    ) -> tuple[CartCheck, ...]:
        item_list = tuple(items)
        if not item_list:
            return ()
        diet_ok = True
        allergen_ok = True
        open_ok = True
        allergens = self._effective_allergens(customer, settings)
        for item in item_list:
            try:
                dish, restaurant = self._find_dish(item.dish_id, self._menus.values())
            except CartError:
                diet_ok = False
                allergen_ok = False
                open_ok = False
                break
            eligibility = evaluate_dish_eligibility(
                customer.profile, restaurant, dish, canonical_allergens=allergens
            )
            if not eligibility.diet_ok:
                diet_ok = False
            if not eligibility.allergen_ok:
                allergen_ok = False
            if not eligibility.restaurant_open_ok:
                open_ok = False

        checks: list[CartCheck] = []
        if diet_ok:
            checks.append("diet")
        if allergen_ok:
            checks.append("listed_allergens")
        if open_ok:
            checks.append("restaurant_open")
        try:
            self._check_budget(customer, settings, subtotal)
        except CartError:
            if raise_on_budget:
                raise
        else:
            checks.append(
                "approved_budget" if subtotal > customer.profile.budget else "default_budget"
            )
        return tuple(checks)

    def _save(
        self,
        customer: EvaluationCustomer,
        state: CustomerCommerce,
        items: dict[str, CartItem],
        restaurant_id: RestaurantId | None,
    ) -> Cart:
        current = state.cart
        item_tuple = tuple(items.values())
        subtotal = sum(item.unit_price * item.quantity for item in item_tuple)
        checkout = self._current_checkout(customer, state).settings
        checks = self._passed_checks(
            customer,
            checkout,
            item_tuple,
            subtotal,
            raise_on_budget=subtotal >= current.subtotal,
        )
        if item_tuple == current.items:
            return current
        cart = Cart(
            restaurant_id=restaurant_id if item_tuple else None,
            items=item_tuple,
            subtotal=subtotal,
            revision=current.revision + 1,
            passed_checks=checks,
        )
        state.cart = cart
        return cart
