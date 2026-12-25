from asyncio import Lock
from os import environ
from typing import Annotated
from uuid import UUID
from weakref import WeakValueDictionary

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from twiggy_genie.domain import DEMO_ADDRESSES
from twiggy_genie.evaluation import EvaluationCustomer, EvaluationProfile


class CustomerProfile(EvaluationProfile):
    model_config = ConfigDict(extra="forbid")
    budget: int = Field(ge=0, le=9_007_199_254_740_991, strict=True)

    def customer(self, owner: UUID) -> EvaluationCustomer:
        profile = EvaluationProfile.model_validate(
            self.model_dump(include=set(EvaluationProfile.model_fields))
        )
        return EvaluationCustomer(owner, profile, self.address or DEMO_ADDRESSES[self.city])


class SavedProfile(CustomerProfile):
    user_id: UUID


class BrowserAuthConfig(BaseModel):
    url: str
    publishable_key: Annotated[str, Field(repr=False)]


class SupabaseUnavailable(Exception):
    pass


class InvalidSession(Exception):
    pass


class SupabaseAccounts:
    def __init__(self, config: BrowserAuthConfig, transport: httpx.AsyncBaseTransport | None):
        self.config = config
        self._locks: WeakValueDictionary[UUID, Lock] = WeakValueDictionary()
        self._http = httpx.AsyncClient(
            base_url=config.url,
            headers={"apikey": config.publishable_key},
            timeout=5,
            trust_env=False,
            transport=transport,
        )

    @classmethod
    def from_environment(cls, transport: httpx.AsyncBaseTransport | None):
        url = environ.get("SUPABASE_URL", "").rstrip("/")
        key = environ.get("SUPABASE_PUBLISHABLE_KEY", "")
        if not url and not key:
            return None
        if not url or not key.startswith("sb_publishable_"):
            raise ValueError("Configure SUPABASE_URL and an sb_publishable_ key.")
        endpoint = httpx.URL(url)
        loopback = endpoint.scheme == "http" and endpoint.host in {"127.0.0.1", "localhost", "::1"}
        if endpoint.scheme != "https" and not loopback:
            raise ValueError("SUPABASE_URL requires HTTPS outside loopback.")
        return cls(BrowserAuthConfig(url=url, publishable_key=key), transport)

    async def close(self) -> None:
        await self._http.aclose()

    def customer_lock(self, owner: UUID) -> Lock:
        return self._locks.setdefault(owner, Lock())

    async def _request(self, method: str, path: str, token: str, **kwargs) -> httpx.Response:
        try:
            response = await self._http.request(
                method,
                path,
                headers={"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})},
                **kwargs,
            )
            if response.status_code == 401 or (
                path == "/auth/v1/user" and response.status_code == 403
            ):
                raise InvalidSession
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise SupabaseUnavailable from error
        return response

    async def verify(self, token: str) -> UUID:
        response = await self._request("GET", "/auth/v1/user", token)
        try:
            return UUID(response.json()["id"])
        except (KeyError, TypeError, ValueError) as error:
            raise SupabaseUnavailable from error

    async def profile(
        self, owner: UUID, token: str, profile: CustomerProfile | None = None
    ) -> CustomerProfile | None:
        path = "/rest/v1/customer_profiles"
        if profile is None:
            response = await self._request("GET", path, token, params={"user_id": f"eq.{owner}"})
        else:
            response = await self._request(
                "POST",
                path,
                token,
                headers={"Prefer": "resolution=merge-duplicates,return=representation"},
                json={**profile.model_dump(mode="json"), "user_id": str(owner)},
            )
        try:
            rows = TypeAdapter(list[SavedProfile]).validate_json(response.content)
        except ValidationError as error:
            raise SupabaseUnavailable from error
        if not rows and profile is None:
            return None
        if len(rows) != 1 or rows[0].user_id != owner:
            raise SupabaseUnavailable
        return CustomerProfile.model_validate(rows[0].model_dump(exclude={"user_id"}))

    async def customer(self, owner: UUID, token: str) -> EvaluationCustomer | None:
        profile = await self.profile(owner, token)
        return profile.customer(owner) if profile is not None else None
