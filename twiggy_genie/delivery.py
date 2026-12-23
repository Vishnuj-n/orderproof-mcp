from math import asin, ceil, cos, radians, sin, sqrt

from pydantic import BaseModel, ConfigDict, Field


class Coordinates(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


def travel_minutes(origin: Coordinates, destination: Coordinates) -> int:
    origin_lat, destination_lat = radians(origin.lat), radians(destination.lat)
    lat_difference = destination_lat - origin_lat
    lng_difference = radians(destination.lng - origin.lng)
    haversine = (
        sin(lat_difference / 2) ** 2
        + cos(origin_lat) * cos(destination_lat) * sin(lng_difference / 2) ** 2
    )
    distance_km = 6371 * 2 * asin(sqrt(min(1, haversine)))
    return ceil(distance_km * 60 / 20)
