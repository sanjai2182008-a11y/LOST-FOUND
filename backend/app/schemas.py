from datetime import datetime
from typing import Literal
from pydantic import BaseModel, EmailStr, Field, field_validator


class RegisterIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    role: Literal["student"] = "student"


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class ItemIn(BaseModel):
    report_type: Literal["lost", "found"]
    name: str = Field(min_length=2, max_length=120)
    category: str = Field(min_length=2, max_length=60)
    description: str = Field(min_length=5, max_length=2000)
    color: str = Field(default="", max_length=60)
    occurred_at: datetime
    location: str = Field(min_length=2, max_length=160)
    distinguishing: str = Field(default="", max_length=1200)
    contact_preference: Literal["in_app", "email"] = "in_app"
    storage_location: str = Field(default="", max_length=160)
    secret_question: str | None = Field(default=None, max_length=500)
    secret_answer: str | None = Field(default=None, max_length=240)

    @field_validator("secret_answer")
    @classmethod
    def answer_required_for_found(cls, value, info):
        if info.data.get("report_type") == "found" and value is not None and len(value.strip()) < 2:
            raise ValueError("Answer must contain at least 2 characters")
        return value


class ItemUpdate(BaseModel):
    description: str | None = Field(default=None, max_length=2000)
    location: str | None = Field(default=None, max_length=160)
    status: Literal["archived"] | None = None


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
