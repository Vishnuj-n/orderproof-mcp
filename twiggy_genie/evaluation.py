from dataclasses import dataclass
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, StringConstraints

type City = Literal["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
type NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

DEMO_ADDRESSES: dict[City, str] = {
    "Bengaluru": "Cubbon Park, Bengaluru",
    "Mumbai": "Gateway of India, Mumbai",
    "Delhi": "India Gate, Delhi",
    "Hyderabad": "Charminar, Hyderabad",
    "Chennai": "Marina Beach, Chennai",
    "Pune": "Shaniwar Wada, Pune",
}


class EvaluationProfile(BaseModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[NonBlank]
    city: City
    budget: int = Field(ge=0, strict=True, description="Default budget in rupees")
    address: NonBlank | None = None


class EvaluationToken(BaseModel):
    token: str


@dataclass(frozen=True)
class EvaluationCustomer:
    id: UUID
    profile: EvaluationProfile
    address: str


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
