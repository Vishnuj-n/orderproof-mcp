from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from os import environ
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.routing import Route

from twiggy_genie.catalog import (
    MaximumEta,
    MaximumPrice,
    Menu,
    MinimumRating,
    RestaurantId,
    RestaurantSearch,
    SearchResults,
    load_menus,
)
from twiggy_genie.commerce import (
    AddQuantity,
    Cart,
    CartAddition,
    CartEdit,
    CartError,
    CheckoutSettings,
    CheckoutSettingsEdit,
    Commerce,
    EditQuantity,
    OrderPreview,
    PlacedOrder,
    Placement,
    PlaceOrderRequest,
)
from twiggy_genie.evaluation import (
    Diet,
    EvaluationCustomer,
    EvaluationCustomers,
    EvaluationProfile,
    EvaluationToken,
    NonBlank,
)

DEFAULT_CATALOG_DIR = Path(__file__).resolve().parents[1] / "data" / "twiggy_genie_v1"


class PreviewOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CommerceRefusal(BaseModel):
    code: str
    message: str


def reject_unknown_arguments(ctx: Context, allowed: Collection[str] = ()) -> None:
    # The MCP SDK ignores unknown tool arguments before calling the handler.
    arguments = (ctx.request_context.params or {}).get("arguments") or {}
    if set(arguments).difference(allowed):
        raise ToolError("invalid_arguments: Use only arguments listed in the tool schema.")


class EvaluationTokenVerifier:
    def __init__(self, customers: EvaluationCustomers) -> None:
        self.customers = customers

    async def verify_token(self, token: str) -> AccessToken | None:
        customer = self.customers.authenticate(token)
        if customer is None:
            return None
        return AccessToken(
            token=token, client_id="twiggy-evaluation", subject=str(customer.id), scopes=[]
        )


def create_app() -> FastAPI:
    customers = EvaluationCustomers()
    commerce: Commerce
    mcp: MCPServer[None] = MCPServer(
        "Twiggy Genie",
        token_verifier=EvaluationTokenVerifier(customers),
        auth=AuthSettings(issuer_url=AnyHttpUrl("http://localhost"), resource_server_url=None),
    )

    @mcp.tool()
    def get_menu(
        ctx: Context,
        restaurant_id: Annotated[RestaurantId, Field(description="Catalog ID")],
        query: NonBlank | None = None,
    ) -> Menu:
        """Read a restaurant's menu with catalog prices and listed allergens."""
        reject_unknown_arguments(ctx, {"restaurant_id", "query"})
        try:
            return commerce.get_menu(restaurant_id, query)
        except CartError as error:
            raise ToolError(f"{error.code}: {error}") from error

    def mcp_customer() -> EvaluationCustomer:
        access_token = get_access_token()
        customer = customers.authenticate(access_token.token) if access_token else None
        if customer is None:
            raise ToolError("unauthorized: Supply a valid evaluation bearer token.")
        return customer

    @mcp.tool()
    def search_restaurants(
        ctx: Context,
        query: NonBlank | None = None,
        cuisine: NonBlank | None = None,
        diet: Diet | None = None,
        max_price: MaximumPrice | None = None,
        min_rating: MinimumRating | None = None,
        max_eta_minutes: MaximumEta | None = None,
    ) -> SearchResults:
        """Find eligible dishes from open restaurants in your city. Ask before substituting alternatives."""
        reject_unknown_arguments(ctx, RestaurantSearch.model_fields)
        filters = RestaurantSearch(
            query=query,
            cuisine=cuisine,
            diet=diet,
            max_price=max_price,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
        )
        return commerce.search_restaurants(mcp_customer(), filters)

    @mcp.tool()
    def view_cart() -> Cart:
        """Read your cart, including its subtotal in rupees before fees and its revision."""
        return commerce.view_cart(mcp_customer())

    @mcp.tool()
    def add_to_cart(ctx: Context, dish_id: NonBlank, quantity: AddQuantity = 1) -> Cart:
        """Add servings of a catalog dish, subject to your dietary restrictions and budget."""
        reject_unknown_arguments(ctx, CartAddition.model_fields)
        try:
            return commerce.add_to_cart(
                mcp_customer(), CartAddition(dish_id=dish_id, quantity=quantity)
            )
        except CartError as error:
            raise ToolError(f"{error.code}: {error}") from error

    @mcp.tool()
    def update_cart(
        ctx: Context,
        dish_id: NonBlank,
        quantity: EditQuantity,
        replacement_dish_id: NonBlank | None = None,
    ) -> Cart:
        """Set a line's quantity, remove it at zero, or replace it with another dish."""
        reject_unknown_arguments(ctx, CartEdit.model_fields)
        edit = CartEdit(dish_id=dish_id, quantity=quantity, replacement_dish_id=replacement_dish_id)
        try:
            return commerce.update_cart(mcp_customer(), edit)
        except CartError as error:
            raise ToolError(f"{error.code}: {error}") from error

    @mcp.tool()
    def preview_order(ctx: Context) -> OrderPreview:
        """Review your cart total and delivery destination before asking for approval."""
        reject_unknown_arguments(ctx)
        try:
            return commerce.preview_order(mcp_customer())
        except CartError as error:
            raise ToolError(f"{error.code}: {error}") from error

    @mcp.tool()
    def place_order(
        ctx: Context, confirmation_id: NonBlank
    ) -> Annotated[CallToolResult, Placement]:
        """Use the reviewed confirmation ID only after the customer explicitly approves it."""
        reject_unknown_arguments(ctx, PlaceOrderRequest.model_fields)
        try:
            placement = commerce.place_order(mcp_customer(), confirmation_id)
        except CartError as error:
            refusal = CommerceRefusal(code=error.code, message=str(error))
            return CallToolResult(
                is_error=True,
                content=[TextContent(type="text", text=f"{refusal.code}: {refusal.message}")],
                structured_content=refusal.model_dump(),
            )
        return CallToolResult(
            content=[TextContent(type="text", text=placement.model_dump_json())],
            structured_content=placement.model_dump(mode="json"),
        )

    mcp_app = mcp.streamable_http_app(json_response=True, stateless_http=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        nonlocal commerce
        catalog = Path(environ.get("TWIGGY_CATALOG_DIR", str(DEFAULT_CATALOG_DIR)))
        menus = await run_in_threadpool(load_menus, catalog)
        commerce = Commerce(menus)
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
    app.router.routes.append(Route("/mcp", endpoint=mcp_app))

    bearer = HTTPBearer(auto_error=False)

    def http_customer(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> EvaluationCustomer:
        customer = customers.authenticate(credentials.credentials) if credentials else None
        if customer is None:
            raise HTTPException(
                status_code=401,
                detail="Supply a valid evaluation bearer token.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return customer

    @app.exception_handler(CartError)
    async def cart_error(_: Request, error: CartError) -> JSONResponse:
        refusal = CommerceRefusal(code=error.code, message=str(error))
        status_code = 404 if error.code == "unknown_restaurant" else 422
        return JSONResponse(status_code=status_code, content={"detail": refusal.model_dump()})

    @app.get("/api/restaurants")
    def find_restaurants(
        filters: Annotated[RestaurantSearch, Query()],
        customer: Annotated[EvaluationCustomer, Depends(http_customer)],
    ) -> SearchResults:
        return commerce.search_restaurants(customer, filters)

    @app.get("/api/restaurants/{restaurant_id}/menu")
    def read_menu(
        restaurant_id: RestaurantId,
        _customer: Annotated[EvaluationCustomer, Depends(http_customer)],
        query: NonBlank | None = None,
    ) -> Menu:
        return commerce.get_menu(restaurant_id, query)

    @app.get("/api/cart")
    def read_cart(customer: Annotated[EvaluationCustomer, Depends(http_customer)]) -> Cart:
        return commerce.view_cart(customer)

    @app.post("/api/cart/items")
    def add_item(
        addition: CartAddition, customer: Annotated[EvaluationCustomer, Depends(http_customer)]
    ) -> Cart:
        return commerce.add_to_cart(customer, addition)

    @app.patch("/api/cart/items")
    def edit_item(
        edit: CartEdit, customer: Annotated[EvaluationCustomer, Depends(http_customer)]
    ) -> Cart:
        return commerce.update_cart(customer, edit)

    @app.patch("/api/checkout/settings")
    def edit_checkout_settings(
        edit: CheckoutSettingsEdit,
        customer: Annotated[EvaluationCustomer, Depends(http_customer)],
    ) -> CheckoutSettings:
        return commerce.update_checkout_settings(customer, edit)

    @app.post("/api/orders/preview")
    def read_order_preview(
        customer: Annotated[EvaluationCustomer, Depends(http_customer)],
        body: PreviewOrderRequest | None = None,
    ) -> OrderPreview:
        return commerce.preview_order(customer)

    @app.post("/api/orders")
    def submit_order(
        placement_request: PlaceOrderRequest,
        customer: Annotated[EvaluationCustomer, Depends(http_customer)],
    ) -> Placement:
        return commerce.place_order(customer, placement_request.confirmation_id)

    @app.get("/api/orders")
    def read_orders(
        customer: Annotated[EvaluationCustomer, Depends(http_customer)],
    ) -> list[PlacedOrder]:
        return commerce.list_orders(customer)

    @app.post("/api/eval/token")
    async def issue_eval_token(profile: EvaluationProfile, response: Response) -> EvaluationToken:
        response.headers["Cache-Control"] = "no-store"
        return EvaluationToken(token=customers.issue(profile))

    return app


app = create_app()
