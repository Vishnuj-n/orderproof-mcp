import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from os import environ
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, RootModel
from starlette.concurrency import run_in_threadpool
from starlette.routing import Route

from twiggy_genie.accounts import (
    BrowserAuthConfig,
    CustomerProfile,
    InvalidSession,
    SupabaseAccounts,
    SupabaseUnavailable,
)
from twiggy_genie.catalog import (
    MaximumEta,
    MaximumPrice,
    Menu,
    MinimumRating,
    MinimumSpice,
    RestaurantId,
    RestaurantSearch,
    SearchQuantity,
    SearchResults,
    load_menus,
)
from twiggy_genie.chat import (
    ChatController,
    ChatHistory,
    ChatSessionList,
    ChatObserver,
    ChatRequest,
    ChatTurn,
    ChatTurnDetails,
    GuardrailTrace,
    ToolTrace,
)
from twiggy_genie.commerce import (
    AddQuantity,
    Cart,
    CartAddition,
    CartEdit,
    CartError,
    CartStatus,
    CheckoutSettings,
    CheckoutSettingsEdit,
    Commerce,
    EditQuantity,
    OrderPreview,
    PlacedOrder,
    Placement,
    PlaceOrderRequest,
)
from twiggy_genie.database import Database, DatabaseUnavailable
from twiggy_genie.domain import Diet, NonBlank
from twiggy_genie.evaluation import (
    EvaluationCustomer,
    EvaluationCustomers,
    EvaluationProfile,
    EvaluationToken,
)
from twiggy_genie.llm import create_fallback_model_client
from twiggy_genie.tracing import flush_tracing

DEFAULT_CATALOG_DIR = Path(__file__).resolve().parents[1] / "data" / "twiggy_genie_v1"
WEB_DIR = Path(__file__).resolve().parents[1] / "web" / "dist"
LOG = logging.getLogger(__name__)


def mcp_transport_security() -> TransportSecuritySettings:
    loopbacks = ("127.0.0.1", "localhost", "[::1]")
    hosts = [value for host in loopbacks for value in (host, f"{host}:*")]
    origins = [f"http://{host}" for host in hosts]

    # Container Apps exposes the revision hostname and the two parts of the stable app hostname.
    app_name = environ.get("CONTAINER_APP_NAME")
    dns_suffix = environ.get("CONTAINER_APP_ENV_DNS_SUFFIX")
    azure_hosts = [
        environ.get("CONTAINER_APP_HOSTNAME", ""),
        f"{app_name}.{dns_suffix}" if app_name and dns_suffix else "",
    ]
    for host in azure_hosts:
        if host:
            hosts.extend((host, f"{host}:443"))
            origins.append(f"https://{host}")

    for key, allowlist in (
        ("TWIGGY_MCP_ALLOWED_HOSTS", hosts),
        ("TWIGGY_MCP_ALLOWED_ORIGINS", origins),
    ):
        for value in environ.get(key, "").split(","):
            entry = value.strip()
            if "*" in entry or entry.casefold() == "null":
                raise ValueError(f"{key} must contain exact hosts or origins.")
            if entry:
                allowlist.append(entry)

    return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)


class PreviewOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CommerceRefusal(BaseModel):
    code: str
    message: str


class CommerceToolOutput[T: BaseModel](RootModel[T | CommerceRefusal]):
    # Legacy MCP's output schema requires an object even when either branch may appear.
    model_config = ConfigDict(json_schema_extra={"type": "object"})


def mcp_result(value: BaseModel) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=value.model_dump_json())],
        structured_content=value.model_dump(mode="json"),
    )


def mcp_refusal(error: CartError) -> CallToolResult:
    return CallToolResult(
        is_error=True,
        content=[TextContent(type="text", text=f"{error.code}: {error}")],
        structured_content=CommerceRefusal(code=error.code, message=str(error)).model_dump(),
    )


def reject_unknown_arguments(ctx: Context, allowed: Collection[str] = ()) -> None:
    # The MCP SDK ignores unknown tool arguments before calling the handler.
    arguments = (ctx.request_context.params or {}).get("arguments") or {}
    if set(arguments).difference(allowed):
        raise ToolError("invalid_arguments: Use only arguments listed in the tool schema.")


def mcp_call(call: Callable[[], BaseModel], ctx: Context, allowed: Collection[str]) -> CallToolResult:
    reject_unknown_arguments(ctx, allowed)
    try:
        return mcp_result(call())
    except CartError as error:
        return mcp_refusal(error)


class CustomerAccessToken(AccessToken):
    owner: UUID = Field(repr=False, exclude=True)
    evaluation_customer: EvaluationCustomer | None = Field(default=None, repr=False, exclude=True)


class ChatToolEvent(BaseModel):
    type: Literal["tool"] = "tool"
    tool: ToolTrace


class ChatReplyDelta(BaseModel):
    type: Literal["reply_delta"] = "reply_delta"
    text: str


class ChatReplyEvent(BaseModel):
    type: Literal["reply"] = "reply"
    turn: ChatTurnDetails


class ChatGuardrailEvent(BaseModel):
    type: Literal["guardrail"] = "guardrail"
    guardrail: GuardrailTrace


class ChatErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    code: Literal["chat_unavailable"] = "chat_unavailable"
    message: str = "Chat is unavailable. Try again."


async def chat_events(
    controller: ChatController, customer: EvaluationCustomer, token: str, body: ChatRequest
) -> AsyncIterator[str]:
    events: asyncio.Queue[
        ChatToolEvent | ChatGuardrailEvent | ChatReplyDelta | ChatReplyEvent | ChatErrorEvent | None
    ]
    events = asyncio.Queue()
    observer = ChatObserver(
        on_tool=lambda tool: events.put_nowait(ChatToolEvent(tool=tool)),
        on_reply=lambda text: events.put_nowait(ChatReplyDelta(text=text)),
        on_guardrail=lambda guardrail: events.put_nowait(ChatGuardrailEvent(guardrail=guardrail)),
    )

    async def run() -> None:
        try:
            turn = await controller.turn(customer, token, body, observer=observer)
            if turn.error is not None:
                LOG.warning(
                    "Chat turn ended with error=%s (status=%s)",
                    turn.error,
                    turn.usage.error_status,
                )
            events.put_nowait(ChatReplyEvent(turn=turn))
        except Exception as error:  # noqa: BLE001 - translate failures after stream headers are sent
            LOG.warning("Chat stream failed (%s)", type(error).__name__)
            events.put_nowait(ChatErrorEvent())
        finally:
            events.put_nowait(None)

    task = asyncio.create_task(run())
    try:
        while (event := await events.get()) is not None:
            yield event.model_dump_json() + "\n"
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def create_app(
    *,
    chat: ChatController | None = None,
    checkout_clock: Callable[[], datetime] | None = None,
    delivery_clock: Callable[[], float] = monotonic,
    supabase_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    customers: EvaluationCustomers
    accounts: SupabaseAccounts | None = None
    commerce: Commerce
    chat_controller: ChatController

    async def resolve_token(token: str) -> EvaluationCustomer | UUID | None:
        if not token:
            return None
        customer = await run_in_threadpool(customers.authenticate, token)
        if customer is not None or accounts is None:
            return customer
        return await accounts.verify(token)

    class TokenVerifier:
        async def verify_token(self, token: str) -> AccessToken | None:
            try:
                identity = await resolve_token(token)
            except (DatabaseUnavailable, InvalidSession, SupabaseUnavailable):
                return None
            if identity is None:
                return None
            evaluation = identity if isinstance(identity, EvaluationCustomer) else None
            owner = identity.id if isinstance(identity, EvaluationCustomer) else identity
            return CustomerAccessToken(
                token=token, client_id="twiggy", subject=str(owner), scopes=[], owner=owner,
                evaluation_customer=evaluation,
            )

    def account_service() -> SupabaseAccounts:
        if accounts is None:
            raise HTTPException(status_code=503, detail="Web sign-in is not configured.")
        return accounts

    @asynccontextmanager
    async def locked_customer(
        identity: EvaluationCustomer | UUID,
        token: str,
        *,
        missing_profile: Callable[[], Exception],
    ) -> AsyncIterator[EvaluationCustomer]:
        if isinstance(identity, EvaluationCustomer):
            yield identity
            return
        service = account_service()
        async with service.customer_lock(identity):
            customer = await service.customer(identity, token)
            if customer is None:
                raise missing_profile()
            yield customer

    mcp: MCPServer[None] = MCPServer(
        "Twiggy Genie",
        token_verifier=TokenVerifier(),
        auth=AuthSettings(issuer_url=AnyHttpUrl("http://localhost"), resource_server_url=None),
    )

    @mcp.tool()
    def get_menu(
        ctx: Context,
        restaurant_id: Annotated[RestaurantId, Field(description="Catalog ID")],
        query: NonBlank | None = None,
    ) -> Annotated[CallToolResult, CommerceToolOutput[Menu]]:
        """Read a restaurant's menu with catalog prices and listed allergens."""
        return mcp_call(lambda: commerce.get_menu(restaurant_id, query), ctx, {"restaurant_id", "query"})

    async def mcp_action(
        action: Callable[[EvaluationCustomer], BaseModel],
        ctx: Context | None = None,
        allowed: Collection[str] = (),
    ) -> CallToolResult:
        if ctx is not None:
            reject_unknown_arguments(ctx, allowed)
        access_token = get_access_token()
        if not isinstance(access_token, CustomerAccessToken):
            raise ToolError("unauthorized: Supply a valid bearer token.")
        identity = access_token.evaluation_customer or access_token.owner
        try:
            async with locked_customer(
                identity,
                access_token.token,
                missing_profile=lambda: ToolError("profile_required: Save your profile to start ordering."),
            ) as customer:
                return mcp_result(await run_in_threadpool(action, customer))
        except (InvalidSession, SupabaseUnavailable) as error:
            raise ToolError("account_unavailable: Verify your session and try again.") from error
        except DatabaseUnavailable as error:
            return mcp_refusal(CartError("storage_unavailable", str(error)))
        except CartError as error:
            return mcp_refusal(error)

    @mcp.tool()
    async def search_restaurants(
        ctx: Context,
        query: NonBlank | None = None,
        cuisine: NonBlank | None = None,
        diet: Diet | None = None,
        max_price: MaximumPrice | None = None,
        min_rating: MinimumRating | None = None,
        max_eta_minutes: MaximumEta | None = None,
        quantity: SearchQuantity | None = None,
        min_spice_level: MinimumSpice | None = None,
    ) -> Annotated[CallToolResult, CommerceToolOutput[SearchResults]]:
        """Find eligible dishes from open restaurants in your city. Ask before substituting alternatives."""
        return await mcp_action(
            lambda customer: commerce.search_restaurants(
                customer,
                RestaurantSearch(
                    query=query,
                    cuisine=cuisine,
                    diet=diet,
                    max_price=max_price,
                    min_rating=min_rating,
                    max_eta_minutes=max_eta_minutes,
                    quantity=quantity,
                    min_spice_level=min_spice_level,
                ),
            ),
            ctx,
            RestaurantSearch.model_fields,
        )

    @mcp.tool()
    async def view_cart(ctx: Context) -> Annotated[CallToolResult, CommerceToolOutput[Cart]]:
        """Read your cart, including its subtotal in rupees before fees and its revision."""
        return await mcp_action(commerce.view_cart, ctx)

    @mcp.tool()
    async def add_to_cart(
        ctx: Context, dish_id: NonBlank, quantity: AddQuantity = 1
    ) -> Annotated[CallToolResult, CommerceToolOutput[Cart]]:
        """Add servings of a catalog dish, subject to your dietary restrictions and budget."""
        return await mcp_action(
            lambda customer: commerce.add_to_cart(customer, CartAddition(dish_id=dish_id, quantity=quantity)),
            ctx,
            CartAddition.model_fields,
        )

    @mcp.tool()
    async def update_cart(
        ctx: Context,
        dish_id: NonBlank,
        quantity: EditQuantity,
        replacement_dish_id: NonBlank | None = None,
    ) -> Annotated[CallToolResult, CommerceToolOutput[Cart]]:
        """Set a line's quantity, remove it at zero, or replace it with another dish."""
        return await mcp_action(
            lambda customer: commerce.update_cart(
                customer,
                CartEdit(dish_id=dish_id, quantity=quantity, replacement_dish_id=replacement_dish_id),
            ),
            ctx,
            CartEdit.model_fields,
        )

    @mcp.tool()
    async def preview_order(ctx: Context) -> Annotated[CallToolResult, CommerceToolOutput[OrderPreview]]:
        """Review your cart total and delivery destination before asking for approval."""
        return await mcp_action(commerce.preview_order, ctx)

    @mcp.tool()
    async def place_order(
        ctx: Context, confirmation_id: NonBlank
    ) -> Annotated[CallToolResult, CommerceToolOutput[Placement]]:
        """Use the reviewed confirmation ID only after the customer explicitly approves it."""
        return await mcp_action(
            lambda customer: commerce.place_order(customer, confirmation_id),
            ctx,
            PlaceOrderRequest.model_fields,
        )

    @mcp.tool()
    async def track_order(
        ctx: Context, order_id: UUID,
    ) -> Annotated[CallToolResult, CommerceToolOutput[PlacedOrder]]:
        """Read the current delivery status of your order."""
        return await mcp_action(
            lambda customer: commerce.track_order(customer, order_id),
            ctx,
            {"order_id"},
        )

    @mcp.tool()
    async def cancel_order(
        ctx: Context, order_id: UUID,
    ) -> Annotated[CallToolResult, CommerceToolOutput[PlacedOrder]]:
        """Cancel your order before preparation begins."""
        return await mcp_action(
            lambda customer: commerce.cancel_order(customer, order_id),
            ctx,
            {"order_id"},
        )

    mcp_app = mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=mcp_transport_security(),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        nonlocal accounts, commerce, chat_controller, customers
        catalog = Path(environ.get("TWIGGY_CATALOG_DIR", str(DEFAULT_CATALOG_DIR)))
        menus = await run_in_threadpool(load_menus, catalog)
        database_url = environ.get("TWIGGY_DATABASE_URL")
        database = Database(database_url) if database_url else None
        customers = EvaluationCustomers(database)
        commerce = Commerce(menus, clock=checkout_clock, delivery_clock=delivery_clock, database=database)
        async def save_order_limit(customer: EvaluationCustomer, limit: int) -> CheckoutSettings:
            edit = CheckoutSettingsEdit(order_limit=limit)
            if accounts is None:
                return await run_in_threadpool(commerce.update_checkout_settings, customer, edit)
            async with accounts.customer_lock(customer.id):
                return await run_in_threadpool(commerce.update_checkout_settings, customer, edit)

        async def save_order_exclusions(
            customer: EvaluationCustomer, excluded: set[str]
        ) -> CheckoutSettings:
            edit = CheckoutSettingsEdit(excluded_allergens=tuple(sorted(excluded)))
            if accounts is None:
                return await run_in_threadpool(commerce.update_checkout_settings, customer, edit)
            async with accounts.customer_lock(customer.id):
                return await run_in_threadpool(commerce.update_checkout_settings, customer, edit)

        limit_env = environ.get("TWIGGY_CHAT_MODEL_REQUEST_LIMIT", "").strip()
        chat_controller = chat or ChatController(
            environ.get("TWIGGY_INTERNAL_MCP_URL", "http://127.0.0.1:8000/mcp"),
            int(limit_env) if limit_env else None,
            on_order_limit=save_order_limit,
            on_order_exclusions=save_order_exclusions,
            fallback_model_factory=create_fallback_model_client,
            database=database,
        )
        accounts = SupabaseAccounts.from_environment(supabase_transport)
        try:
            async with mcp_app.router.lifespan_context(mcp_app):
                yield
        finally:
            await chat_controller.close()
            if accounts is not None:
                await accounts.close()
            if database is not None:
                await run_in_threadpool(database.close)
            flush_tracing()

    app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
    app.router.routes.append(Route("/mcp", endpoint=mcp_app))

    bearer = HTTPBearer(auto_error=False)

    def unauthorized() -> HTTPException:
        return HTTPException(
            status_code=401,
            detail="Supply a valid bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    def missing_http_profile() -> HTTPException:
        return HTTPException(status_code=409, detail="Save your profile to start ordering.")

    async def authenticate_bearer(
        credentials: HTTPAuthorizationCredentials | None,
    ) -> tuple[str, EvaluationCustomer | UUID]:
        token = credentials.credentials if credentials else ""
        identity = await resolve_token(token)
        if identity is None:
            raise unauthorized()
        return token, identity

    async def http_customer(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> AsyncIterator[EvaluationCustomer]:
        token, identity = await authenticate_bearer(credentials)
        async with locked_customer(identity, token, missing_profile=missing_http_profile) as customer:
            yield customer

    async def chat_identity(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> tuple[str, EvaluationCustomer]:
        token, identity = await authenticate_bearer(credentials)
        async with locked_customer(identity, token, missing_profile=missing_http_profile) as customer:
            return token, customer

    @app.get("/api/chat/history")
    async def chat_history(
        response: Response,
        identity: Annotated[tuple[str, EvaluationCustomer], Depends(chat_identity)],
        session_id: str | None = None,
    ) -> ChatHistory:
        response.headers["Cache-Control"] = "no-store"
        _, customer = identity
        return await chat_controller.history(customer.id, session_id=session_id)

    @app.get("/api/chat/sessions")
    async def list_chat_sessions(
        response: Response,
        identity: Annotated[tuple[str, EvaluationCustomer], Depends(chat_identity)],
    ) -> ChatSessionList:
        response.headers["Cache-Control"] = "no-store"
        _, customer = identity
        return await chat_controller.list_sessions(customer.id)

    @app.post("/api/chat/sessions")
    async def create_chat_session(
        response: Response,
        identity: Annotated[tuple[str, EvaluationCustomer], Depends(chat_identity)],
    ) -> ChatHistory:
        response.headers["Cache-Control"] = "no-store"
        _, customer = identity
        return await chat_controller.new_session(customer.id)

    @app.post("/api/chat/sessions/{session_id}/select")
    async def select_chat_session(
        session_id: str,
        response: Response,
        identity: Annotated[tuple[str, EvaluationCustomer], Depends(chat_identity)],
    ) -> ChatHistory:
        response.headers["Cache-Control"] = "no-store"
        _, customer = identity
        try:
            return await chat_controller.select_session(customer.id, session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Chat session not found.") from exc

    @app.delete("/api/chat/sessions/{session_id}")
    async def delete_chat_session(
        session_id: str,
        response: Response,
        identity: Annotated[tuple[str, EvaluationCustomer], Depends(chat_identity)],
    ) -> ChatHistory:
        response.headers["Cache-Control"] = "no-store"
        _, customer = identity
        try:
            return await chat_controller.delete_session(customer.id, session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Chat session not found.") from exc

    @app.delete("/api/chat/history")
    async def clear_chat_history(
        response: Response,
        identity: Annotated[tuple[str, EvaluationCustomer], Depends(chat_identity)],
    ) -> ChatHistory:
        response.headers["Cache-Control"] = "no-store"
        _, customer = identity
        await chat_controller.reset(customer.id)
        return ChatHistory(messages=[])

    @app.post("/api/chat")
    async def chat_turn(
        body: ChatRequest,
        response: Response,
        identity: Annotated[tuple[str, EvaluationCustomer], Depends(chat_identity)],
    ) -> ChatTurn:
        response.headers["Cache-Control"] = "no-store"
        token, customer = identity
        return await chat_controller.turn(customer, token, body)

    @app.post("/api/chat/stream")
    async def stream_chat(
        body: ChatRequest,
        identity: Annotated[tuple[str, EvaluationCustomer], Depends(chat_identity)],
    ) -> StreamingResponse:
        token, customer = identity
        return StreamingResponse(
            chat_events(chat_controller, customer, token, body),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.exception_handler(InvalidSession)
    async def invalid_session(_: Request, __: InvalidSession) -> JSONResponse:
        error = unauthorized()
        return JSONResponse(
            status_code=error.status_code, content={"detail": error.detail}, headers=error.headers,
        )

    @app.exception_handler(SupabaseUnavailable)
    async def account_unavailable(_: Request, __: SupabaseUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "Account service is unavailable."})

    @app.exception_handler(DatabaseUnavailable)
    async def storage_unavailable(_: Request, error: DatabaseUnavailable) -> JSONResponse:
        refusal = CommerceRefusal(code="storage_unavailable", message=str(error))
        return JSONResponse(status_code=503, content={"detail": refusal.model_dump()})

    @app.get("/api/auth/config")
    async def auth_config(response: Response) -> BrowserAuthConfig:
        response.headers["Cache-Control"] = "no-store"
        return account_service().config

    async def verified_session(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> tuple[SupabaseAccounts, UUID, str]:
        if credentials is None:
            raise unauthorized()
        service = account_service()
        token = credentials.credentials
        return service, await service.verify(token), token

    @app.get("/api/profile")
    async def read_profile(
        response: Response,
        session: Annotated[tuple[SupabaseAccounts, UUID, str], Depends(verified_session)],
    ) -> CustomerProfile | None:
        response.headers["Cache-Control"] = "no-store"
        service, owner, token = session
        return await service.profile(owner, token)

    @app.put("/api/profile")
    async def save_profile(
        profile: CustomerProfile,
        response: Response,
        session: Annotated[tuple[SupabaseAccounts, UUID, str], Depends(verified_session)],
    ) -> CustomerProfile:
        response.headers["Cache-Control"] = "no-store"
        service, owner, token = session
        async with service.customer_lock(owner):
            previous = await service.profile(owner, token)
            saved = await service.profile(owner, token, profile)
            if saved is None:
                raise SupabaseUnavailable
            if previous != profile:
                await run_in_threadpool(commerce.profile_changed, profile.customer(owner))
        return saved

    @app.exception_handler(CartError)
    async def cart_error(_: Request, error: CartError) -> JSONResponse:
        refusal = CommerceRefusal(code=error.code, message=str(error))
        status_code = 404 if error.code in {"unknown_restaurant", "unknown_order"} else 422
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

    @app.get("/api/cart/status")
    def read_cart_status(customer: Annotated[EvaluationCustomer, Depends(http_customer)]) -> CartStatus:
        return commerce.cart_status(customer)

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

    @app.get("/api/orders/{order_id}")
    def read_order(
        order_id: UUID, customer: Annotated[EvaluationCustomer, Depends(http_customer)]
    ) -> PlacedOrder:
        return commerce.track_order(customer, order_id)

    @app.post("/api/orders/{order_id}/cancel")
    def cancel_owned_order(
        order_id: UUID, customer: Annotated[EvaluationCustomer, Depends(http_customer)]
    ) -> PlacedOrder:
        return commerce.cancel_order(customer, order_id)

    @app.post("/api/eval/token")
    def issue_eval_token(profile: EvaluationProfile, response: Response) -> EvaluationToken:
        response.headers["Cache-Control"] = "no-store"
        return EvaluationToken(token=customers.issue(profile))

    if (WEB_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="web-assets")

    @app.get("/", include_in_schema=False)
    def web() -> FileResponse:
        path = WEB_DIR / "index.html"
        if not path.is_file():
            raise HTTPException(status_code=503, detail="Build the React app in web/ first.")
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
