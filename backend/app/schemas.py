from datetime import datetime, timezone
import math
from typing import Literal
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator


class RegisterIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    role: Literal["student"] = "student"


class LoginIn(BaseModel):
    # Login must accept the reserved .test addresses used by local demo accounts.
    # New account registration continues to use strict EmailStr validation.
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str


class ItemIn(BaseModel):
    report_type: Literal["lost", "found"]
    visibility: Literal["public", "private"] = "public"
    name: str = Field(min_length=2, max_length=120)
    category: str = Field(min_length=2, max_length=60)
    description: str = Field(min_length=5, max_length=2000)
    color: str = Field(default="", max_length=60)
    occurred_at: datetime
    location: str = Field(min_length=2, max_length=160)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    hide_location_on_map: bool = False
    distinguishing: str = Field(default="", max_length=1200)
    contact_preference: Literal["in_app", "email"] = "in_app"
    storage_location: str = Field(default="", max_length=160)
    secret_question: str | None = Field(default=None, max_length=500)
    secret_answer: str | None = Field(default=None, max_length=240)

    @field_validator("name", "category", "description", "location")
    @classmethod
    def trim_required_fields(cls, value, info):
        trimmed = value.strip()
        minimum = {"name": 2, "category": 2, "description": 5, "location": 2}[info.field_name]
        if len(trimmed) < minimum:
            raise ValueError(f"{info.field_name.replace('_', ' ').title()} must contain at least {minimum} non-space characters")
        return trimmed

    @field_validator("secret_question")
    @classmethod
    def trim_private_question(cls, value):
        if value is None:
            return value
        trimmed = value.strip()
        if trimmed and len(trimmed) < 5:
            raise ValueError("Private ownership question must contain at least 5 characters")
        return trimmed

    @field_validator("occurred_at")
    @classmethod
    def reject_future_dates(cls, value):
        aware = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
        if aware > datetime.now(timezone.utc):
            raise ValueError("Lost/found date cannot be in the future")
        return aware

    @model_validator(mode="after")
    def validate_coordinates(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Latitude and longitude must be provided together")
        if self.latitude is not None and (not math.isfinite(self.latitude) or not math.isfinite(self.longitude)):
            raise ValueError("Location coordinates must be finite numbers")
        return self

    @field_validator("secret_answer")
    @classmethod
    def answer_required_for_found(cls, value, info):
        if info.data.get("report_type") == "found" and value is not None and len(value.strip()) < 2:
            raise ValueError("Answer must contain at least 2 characters")
        return value


class ItemUpdate(BaseModel):
    description: str | None = Field(default=None, max_length=2000)
    location: str | None = Field(default=None, max_length=160)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    hide_location_on_map: bool | None = None
    status: Literal["archived"] | None = None
    visibility: Literal["public", "private"] | None = None

    @model_validator(mode="after")
    def validate_coordinates(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Latitude and longitude must be provided together")
        if self.latitude is not None and (not math.isfinite(self.latitude) or not math.isfinite(self.longitude)):
            raise ValueError("Location coordinates must be finite numbers")
        return self


class ClaimIn(BaseModel):
    question_id: int
    answer: str = Field(min_length=1, max_length=240)


class ReviewIn(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=1000)


class RecoveryIn(BaseModel):
    status: Literal["collection_scheduled", "recovered"]
    note: str = Field(default="", max_length=1000)


class RoleIn(BaseModel):
    role: Literal["student", "staff", "administrator"]


class AvailabilityIn(BaseModel):
    available: bool


class FraudIn(BaseModel):
    item_id: int | None = None
    match_id: int | None = None
    reason: str = Field(min_length=3, max_length=80)
    details: str = Field(default="", max_length=1500)

    @model_validator(mode="after")
    def target_required(self):
        if self.item_id is None and self.match_id is None:
            raise ValueError("Report an item or a potential match")
        return self


class FraudReviewIn(BaseModel):
    status: Literal["reviewing", "resolved", "dismissed"]
    resolution: str = Field(default="", max_length=1000)


class HandoverIn(BaseModel):
    token: str = Field(min_length=20, max_length=160)
