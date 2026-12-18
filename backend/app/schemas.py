"""Request/response schemas. Response models never include password hashes or owner ids."""

import re
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
)

from app.models import AUDIENCE_SIZE_MAX
from app.taxonomy import CATEGORIES, CATEGORY_IDS

PASSWORD_MIN_LENGTH = 15
PASSWORD_MAX_LENGTH = 1024  # long passphrases allowed; bounded to cap hashing cost


def normalize_email(value: str) -> str:
    return value.strip().lower()


class SignupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr = Field(max_length=320)
    password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)

    @field_validator("email", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("email", mode="after")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_email(value)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)

    @field_validator("email", mode="after")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_email(value)


class UserOut(BaseModel):
    id: uuid.UUID
    email: str
    onboarding_completed: bool
    # Display only (to show the Admin link). Every /admin route re-checks the database; this is never an authority.
    is_admin: bool = False


NoteContent = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10_000)]


class NoteCreate(BaseModel):
    # extra="forbid": clients cannot supply user_id/id; ownership is assigned server-side.
    model_config = ConfigDict(extra="forbid")
    content: NoteContent


class NoteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: NoteContent


class NoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    content: str
    created_at: datetime
    updated_at: datetime


# --- Creator profile / onboarding -------------------------------------------------------

DISPLAY_NAME_MAX_LENGTH = 100
IG_HANDLE_MAX_LENGTH = 30
# Instagram usernames: 1-30 of [a-z0-9._], not starting/ending with "." and no "..".
IG_HANDLE_RE = re.compile(r"^(?!\.)(?!.*\.\.)(?!.*\.$)[a-z0-9._]{1,30}$")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def normalize_ig_handle(value: str) -> str:
    """Trim whitespace, drop one optional leading '@', lowercase."""
    return value.strip().removeprefix("@").lower()


class ProfileUpsert(BaseModel):
    """Body of POST /users/profile. Ownership, ids and all timestamps are server-assigned;
    any such field in the body is rejected (extra="forbid")."""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=DISPLAY_NAME_MAX_LENGTH)
    categories: list[str] = Field(min_length=1, max_length=len(CATEGORIES))
    # strict: rejects "1000", 10.5 and true instead of coercing them.
    audience_size: int = Field(strict=True, ge=0, le=AUDIENCE_SIZE_MAX)
    ig_handle: str = Field(min_length=1, max_length=IG_HANDLE_MAX_LENGTH)
    # Optional at the schema level so a missing value yields the documented 400, not 422.
    accept_terms: StrictBool | None = None
    terms_version: str | None = Field(default=None, max_length=64)

    @field_validator("display_name", mode="before")
    @classmethod
    def _strip_display_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("display_name", mode="after")
    @classmethod
    def _no_control_chars(cls, value: str) -> str:
        if _CONTROL_CHARS.search(value):
            raise ValueError("Display name must not contain control characters")
        return value

    @field_validator("categories", mode="after")
    @classmethod
    def _valid_unique_categories(cls, value: list[str]) -> list[str]:
        unknown = [c for c in value if c not in CATEGORY_IDS]
        if unknown:
            raise ValueError(f"Unsupported category: {unknown[0][:40]}")
        if len(set(value)) != len(value):
            raise ValueError("Duplicate categories are not allowed")
        return value

    @field_validator("ig_handle", mode="before")
    @classmethod
    def _normalize_handle(cls, value: object) -> object:
        return normalize_ig_handle(value) if isinstance(value, str) else value

    @field_validator("ig_handle", mode="after")
    @classmethod
    def _valid_handle(cls, value: str) -> str:
        if not IG_HANDLE_RE.fullmatch(value):
            raise ValueError(
                "Instagram usernames use 1-30 letters, numbers, periods or underscores, "
                "and cannot start or end with a period or contain consecutive periods"
            )
        return value


class ProfileOut(BaseModel):
    display_name: str
    categories: list[str]
    audience_size: int
    ig_handle: str
    onboarding_completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    terms_version: str | None
    terms_accepted_at: datetime | None
    # Everything above was entered by the creator. Nothing is verified with Instagram yet.
    data_source: Literal["self_reported"] = "self_reported"
    instagram_verified: Literal[False] = False


class CategoryOut(BaseModel):
    id: str
    label: str


class LegalInfoOut(BaseModel):
    terms_version: str
    placeholder: bool
    terms_path: str
    privacy_path: str
