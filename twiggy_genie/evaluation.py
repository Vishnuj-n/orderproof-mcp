import warnings
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from re import sub
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, StringConstraints, model_validator

from twiggy_genie.database import Database
from twiggy_genie.delivery import Coordinates

type City = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
type Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
type NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

KNOWN_ALLERGENS: frozenset[str] = frozenset(
    {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}
)

ALLERGEN_ALIASES: dict[str, str] = {
    "eggs": "egg",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "ground_nut": "peanut",
    "ground_nuts": "peanut",
    "mungfali": "peanut",
    "mungphali": "peanut",
    "moongfali": "peanut",
    "moongphali": "peanut",
    "singdana": "peanut",
    "shengdana": "peanut",
    "tree_nuts": "tree_nut",
    "nut": "nuts",
    "milk": "dairy",
    "milk_products": "dairy",
    "dairy_products": "dairy",
    "cow_milk": "dairy",
    "cow's_milk": "dairy",
    "casein": "dairy",
    "whey": "dairy",
    "lactose": "dairy",
    "soya": "soy",
    "soybean": "soy",
    "soybeans": "soy",
    "wheat": "gluten",
    "crustacean": "shellfish",
    "crustaceans": "shellfish",
}

BROAD_ALLERGEN_EXPANSIONS: dict[str, frozenset[str]] = {
    "nuts": frozenset({"peanut", "tree_nut"}),
}

_TRACE_PREFIX = (
    r"^(?:may\s+contain\s+(?:traces?\s+of\s+)?|traces?\s+of\s+|contains?\s+(?:traces?\s+of\s+)?)+"
)
_TRACE_SUFFIX = r"(?:\s+traces?)+$"


def canonical_allergen(tag: str) -> str:
    spaced = sub(r"[\s_-]+", " ", tag.strip().casefold())
    cleaned = sub(_TRACE_SUFFIX, "", sub(_TRACE_PREFIX, "", spaced)).strip()
    normalized = cleaned.replace(" ", "_")
    return ALLERGEN_ALIASES.get(normalized, normalized)


def expand_allergen(tag: str) -> frozenset[str]:
    canonical = canonical_allergen(tag)
    return BROAD_ALLERGEN_EXPANSIONS.get(canonical, frozenset({canonical}))


def unrecognized_allergens(tags: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for tag in tags:
        canonical = canonical_allergen(tag)
        if (
            canonical not in KNOWN_ALLERGENS
            and canonical not in BROAD_ALLERGEN_EXPANSIONS
            and canonical not in seen
        ):
            seen.append(canonical)
    return seen

DEMO_ADDRESSES: dict[City, str] = {
    "Bengaluru": "Cubbon Park, Bengaluru",
    "Mumbai": "Gateway of India, Mumbai",
    "Delhi": "India Gate, Delhi",
    "Hyderabad": "Charminar, Hyderabad",
    "Chennai": "Marina Beach, Chennai",
    "Pune": "Shaniwar Wada, Pune",
}

DEMO_COORDINATES: dict[City, Coordinates] = {
    "Bengaluru": Coordinates(lat=12.9763, lng=77.5929),
    "Mumbai": Coordinates(lat=18.9220, lng=72.8347),
    "Delhi": Coordinates(lat=28.6129, lng=77.2295),
    "Hyderabad": Coordinates(lat=17.3616, lng=78.4747),
    "Chennai": Coordinates(lat=13.0500, lng=80.2824),
    "Pune": Coordinates(lat=18.5195, lng=73.8553),
}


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
