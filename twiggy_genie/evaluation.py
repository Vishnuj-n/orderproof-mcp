from dataclasses import dataclass
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, StringConstraints, model_validator

from twiggy_genie.delivery import Coordinates

type City = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
type Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
type NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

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
    def __init__(self) -> None:
        self._by_token: dict[str, EvaluationCustomer] = {}

    def issue(self, profile: EvaluationProfile) -> str:
        token = token_urlsafe(32)
        self._by_token[token] = EvaluationCustomer(
            id=uuid4(), profile=profile, address=profile.address or DEMO_ADDRESSES[profile.city]
        )
        return token

    def authenticate(self, token: str) -> EvaluationCustomer | None:
        return self._by_token.get(token)
