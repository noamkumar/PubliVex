from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

FACILITY_TYPES = Literal["railway_station", "mall", "custom"]
LOCATION_TYPES = Literal["building", "floor", "zone", "platform", "room", "area"]


class FacilityCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    facility_type: FACILITY_TYPES
    address_label: str | None = Field(default=None, max_length=255)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Facility name must be at least 2 characters.")
        return cleaned


class FacilityUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    facility_type: FACILITY_TYPES | None = None
    address_label: str | None = Field(default=None, max_length=255)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Facility name must be at least 2 characters.")
        return cleaned


class LocationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    location_type: LOCATION_TYPES
    parent_id: int | None = None
    map_x: float | None = None
    map_y: float | None = None

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Location name is required.")
        return cleaned


class LocationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    location_type: LOCATION_TYPES | None = None
    parent_id: int | None = None
    is_active: bool | None = None
    clear_parent: bool = False
    map_x: float | None = None
    map_y: float | None = None

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Location name cannot be empty.")
        return cleaned


class LocationNode(BaseModel):
    id: int
    facility_id: int
    parent_id: int | None
    name: str
    location_type: str
    map_x: float | None
    map_y: float | None
    is_active: bool
    path: str
    created_at: str
    children: list["LocationNode"] = Field(default_factory=list)


class FacilityOut(BaseModel):
    id: int
    name: str
    facility_type: str
    address_label: str | None
    created_at: str
    locations: list[LocationNode] = Field(default_factory=list)
