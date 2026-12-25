from datetime import UTC, datetime
from uuid import uuid4

import pytest

from twiggy_genie.catalog import Dish, Menu, Restaurant
from twiggy_genie.commerce import CartAddition, CartError, Commerce
from twiggy_genie.evaluation import EvaluationCustomer, EvaluationProfile


@pytest.fixture
def customer() -> EvaluationCustomer:
    return EvaluationCustomer(
        id=uuid4(),
        profile=EvaluationProfile(diet="veg", allergens=["peanut"], city="Pune", budget=3000),
        address="Shaniwar Wada, Pune",
    )


@pytest.fixture
def menu() -> Menu:
    restaurant = Restaurant(
        id="R023", name="Chaat Point 23", city="Pune", cuisine="Chaat", rating=4.0, is_open=True
    )
    dish = Dish(
        id="D0562",
        restaurant_id=restaurant.id,
        name="Fruit Custard (Special)",
        veg_type="veg",
        jain_friendly=True,
        spice_level=0,
        allergens=["dairy"],
        price=100,
        prep_minutes=15,
        rating=4.0,
    )
    return Menu(restaurant=restaurant, dishes=[dish])


@pytest.mark.parametrize("quantity", [1, 21])
def test_expired_confirmation_cannot_create_an_order(
    menu: Menu, customer: EvaluationCustomer, quantity: int
) -> None:
    now = datetime(2026, 12, 22, tzinfo=UTC)
    commerce = Commerce({menu.restaurant.id: menu}, clock=lambda: now)
    cart = commerce.add_to_cart(customer, CartAddition(dish_id="D0562", quantity=quantity))
    preview = commerce.preview_order(customer)
    if quantity == 21:
        challenge = commerce.place_order(customer, preview.confirmation_id).result
        assert challenge.kind == "additional_approval_required"
        confirmation_id = challenge.confirmation_id
        now = challenge.expires_at
    else:
        confirmation_id = preview.confirmation_id
        now = preview.expires_at

    with pytest.raises(CartError) as failure:
        commerce.place_order(customer, confirmation_id)
    assert failure.value.code == "confirmation_expired"
    assert commerce.list_orders(customer) == []
    assert commerce.view_cart(customer) == cart


@pytest.mark.parametrize("catalog_change", ["price", "closed", "allergen", "removed"])
def test_placement_rechecks_catalog(
    menu: Menu, customer: EvaluationCustomer, catalog_change: str
) -> None:
    commerce = Commerce({menu.restaurant.id: menu})
    cart = commerce.add_to_cart(customer, CartAddition(dish_id="D0562"))
    preview = commerce.preview_order(customer)
    assert preview.summary.total == 100

    if catalog_change == "price":
        menu.dishes[0].price = 125
    elif catalog_change == "closed":
        menu.restaurant.is_open = False
    elif catalog_change == "allergen":
        menu.dishes[0].allergens.append("peanut")
    else:
        menu.dishes.clear()
        with pytest.raises(CartError) as missing_dish:
            commerce.add_to_cart(customer, CartAddition(dish_id="D0562"))
        assert missing_dish.value.code == "unknown_dish"

    with pytest.raises(CartError) as failure:
        commerce.place_order(customer, preview.confirmation_id)
    assert failure.value.code == "stale_preview"
    assert commerce.list_orders(customer) == []
    assert commerce.view_cart(customer) == cart

    if catalog_change == "price":
        assert commerce.preview_order(customer).summary.total == 125
        menu.dishes[0].price = 100
        with pytest.raises(CartError) as still_stale:
            commerce.place_order(customer, preview.confirmation_id)
        assert still_stale.value.code == "stale_preview"
        assert commerce.list_orders(customer) == []


def test_profile_change_revalidates_cart_checks(
    menu: Menu, customer: EvaluationCustomer
) -> None:
    commerce = Commerce({menu.restaurant.id: menu})
    added = commerce.add_to_cart(customer, CartAddition(dish_id="D0562"))
    assert "listed_allergens" in added.passed_checks
    assert "diet" in added.passed_checks

    updated = EvaluationCustomer(
        id=customer.id,
        profile=customer.profile.model_copy(update={"allergens": ["peanut", "dairy"]}),
        address=customer.address,
    )
    commerce.profile_changed(updated)
    after = commerce.view_cart(updated)
    assert after.revision > added.revision
    assert "listed_allergens" not in after.passed_checks
    assert "diet" in after.passed_checks

    with pytest.raises(CartError) as failure:
        commerce.preview_order(updated)
    assert failure.value.code == "allergen_conflict"
