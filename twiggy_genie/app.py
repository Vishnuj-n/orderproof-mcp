from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from os import environ
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Response
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import AnyHttpUrl, Field
from starlette.routing import Route

from twiggy_genie.catalog import Menu, load_menus
from twiggy_genie.evaluation import EvaluationCustomers, EvaluationProfile, EvaluationToken

DEFAULT_CATALOG_DIR = Path(__file__).resolve().parents[1] / "data" / "twiggy_genie_v1"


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
    menus: dict[str, Menu]
    mcp: MCPServer[None] = MCPServer(
        "Twiggy Genie",
        token_verifier=EvaluationTokenVerifier(customers),
        auth=AuthSettings(issuer_url=AnyHttpUrl("http://localhost"), resource_server_url=None),
    )

    @mcp.tool()
    def get_menu(
        restaurant_id: Annotated[str, Field(pattern=r"^R[0-9]{3}$", description="Catalog ID")],
    ) -> Menu:
        """Read a restaurant's menu with catalog prices and listed allergens."""
        menu = menus.get(restaurant_id)
        if menu is None:
            raise ToolError(f"Unknown restaurant ID: {restaurant_id}")
        return menu

    mcp_app = mcp.streamable_http_app(json_response=True, stateless_http=True)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        nonlocal menus
        menus = load_menus(Path(environ.get("TWIGGY_CATALOG_DIR", str(DEFAULT_CATALOG_DIR))))
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
    app.router.routes.append(Route("/mcp", endpoint=mcp_app))

    @app.post("/api/eval/token")
    async def issue_eval_token(profile: EvaluationProfile, response: Response) -> EvaluationToken:
        response.headers["Cache-Control"] = "no-store"
        return EvaluationToken(token=customers.issue(profile))

    return app


app = create_app()
