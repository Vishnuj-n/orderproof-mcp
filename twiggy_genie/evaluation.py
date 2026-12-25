import warnings
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, model_validator

from twiggy_genie.database import Database
from twiggy_genie.delivery import Coordinates
from twiggy_genie.domain import (
    DEMO_ADDRESSES,
    DEMO_COORDINATES,
    City,
    Diet,
    NonBlank,
    unrecognized_allergens,
)


class EvaluationProfile(BaseModel):
    diet: Diet
    allergens: list[NonBlank]
    city: City
    budget: int = Field(ge=0, strict=True, description="Default budget in rupees")
    address: NonBlank | None = None
    coordinates: Coordinates | None = None

    @model_validator(mode="after")
    def require_address_for_coordinates(self) -> "EvaluationProfile":
        if self.coordinates is not None and self.address is None:
            raise ValueError("Supply the address associated with these coordinates.")
        return self

    @model_validator(mode="after")
    def warn_unrecognized_allergens(self) -> "EvaluationProfile":
        unknown = unrecognized_allergens(self.allergens)
        if unknown:
            warnings.warn(
                f"Unrecognized allergen tag(s): {', '.join(unknown)}",
                UserWarning,
                stacklevel=2,
            )
        return self


class EvaluationToken(BaseModel):
    token: str


@dataclass(frozen=True)
class EvaluationCustomer:
    id: UUID
    profile: EvaluationProfile
    address: str

    def coordinates_for(self, destination: str) -> Coordinates | None:
        city = self.profile.city
        normalized = destination.casefold()
        if self.profile.coordinates is not None and normalized == self.address.casefold():
            return self.profile.coordinates
        if normalized == DEMO_ADDRESSES[city].casefold():
            return DEMO_COORDINATES[city]
        return None


class EvaluationCustomers:
    def __init__(self, database: Database | None = None) -> None:
        self._database = database
        self._by_token: dict[str, EvaluationCustomer] = {}

    def issue(self, profile: EvaluationProfile) -> str:
        token = token_urlsafe(32)
        customer = EvaluationCustomer(
            id=uuid4(), profile=profile, address=profile.address or DEMO_ADDRESSES[profile.city]
        )
        if self._database is None:
            self._by_token[token] = customer
        else:
            with self._database.transaction() as connection:
                connection.execute(
                    "INSERT INTO twiggy_private.evaluation_customers VALUES (%s, %s, %s)",
                    (sha256(token.encode()).digest(), customer.id, Jsonb(profile.model_dump(mode="json"))),
                )
        return token

    def authenticate(self, token: str) -> EvaluationCustomer | None:
        if self._database is None:
            return self._by_token.get(token)
        if len(token) != 43 or not token.isascii():
            return None
        with self._database.transaction() as connection:
            row = connection.execute(
                "SELECT customer_id, profile FROM twiggy_private.evaluation_customers "
                "WHERE token_digest = %s",
                (sha256(token.encode()).digest(),),
            ).fetchone()
        if row is None:
            return None
        owner, stored_profile = row
        profile = EvaluationProfile.model_validate(stored_profile)
        return EvaluationCustomer(owner, profile, profile.address or DEMO_ADDRESSES[profile.city])
