"""Pydantic schemas for the brand & source registry (shared platform data)."""

import re
import uuid
from datetime import datetime
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from app.models import SOURCE_TYPES
from app.normalization import normalize_country_code, normalize_language_code, normalize_name, normalize_url

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
T = TypeVar("T")

MAX_ALIASES = 25
MAX_CLASSIFICATIONS = 10
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def _strip(value: object) -> object:
    return value.strip() if isinstance(value, str) else value


def _clean_text(value: str) -> str:
    if _CONTROL.search(value):
        raise ValueError("Must not contain control characters")
    if not normalize_name(value):
        raise ValueError("Must contain at least one letter or digit")
    return value


_CONTROL_EXCEPT_WS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _description(value: str) -> str:
    if _CONTROL_EXCEPT_WS.search(value):  # newlines and tabs are fine in descriptions
        raise ValueError("Must not contain control characters")
    return value


Name = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=200), AfterValidator(_clean_text)]
Description = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=5000), AfterValidator(_description)]
PublicUrl = Annotated[str, Field(min_length=1, max_length=2048), AfterValidator(normalize_url)]
CountryCode = Annotated[str, AfterValidator(normalize_country_code)]
LanguageCode = Annotated[str, AfterValidator(normalize_language_code)]
TermKey = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")]
SourceType = Literal["rss", "news_website", "brand_website", "sitemap", "press_release", "public_api"]
assert set(SourceType.__args__) == set(SOURCE_TYPES)  # keep the API and DB lists in sync


def _unique_keys(values: list[str] | None) -> list[str] | None:
    if values is not None and len(set(values)) != len(values):
        raise ValueError("Duplicate classification keys are not allowed")
    return values


def _unique_aliases(values: list[str] | None) -> list[str] | None:
    if values is None:
        return None
    seen: set[str] = set()
    for alias in values:
        norm = normalize_name(alias)
        if norm in seen:
            raise ValueError(f"Duplicate alias after normalization: {alias[:60]!r}")
        seen.add(norm)
    return values


TermKeys = Annotated[list[TermKey], Field(max_length=MAX_CLASSIFICATIONS), AfterValidator(_unique_keys)]
Aliases = Annotated[list[Name], Field(max_length=MAX_ALIASES), AfterValidator(_unique_aliases)]


# --- taxonomy ---------------------------------------------------------------------------------


class TermOut(BaseModel):
    key: str
    label: str


class BrandTaxonomyOut(BaseModel):
    industries: list[TermOut]
    business_models: list[TermOut]


# --- brands ----------------------------------------------------------------------------------


class BrandCreate(BaseModel):
    """Admin brand creation. discovery_method is always 'manual' via the API."""

    model_config = ConfigDict(extra="forbid")

    name: Name
    description: Description | None = None
    website: PublicUrl | None = None
    logo_url: PublicUrl | None = None
    country_code: CountryCode | None = None
    is_active: bool = True
    industries: TermKeys = []
    business_models: TermKeys = []
    aliases: Aliases = []


class BrandUpdate(BaseModel):
    """PATCH: only provided fields change. Lists (industries, business_models, aliases)
    replace the current set. Nullable fields accept null to clear them."""

    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    description: Description | None = None
    website: PublicUrl | None = None
    logo_url: PublicUrl | None = None
    country_code: CountryCode | None = None
    is_active: bool | None = None
    industries: TermKeys | None = None
    business_models: TermKeys | None = None
    aliases: Aliases | None = None

    @field_validator("name", "is_active", "industries", "business_models", "aliases")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("May be omitted but not null")
        return value


class PossibleDuplicate(BaseModel):
    id: uuid.UUID
    name: str
    canonical_domain: str | None
    reason: Literal["same_name_different_domain", "same_domain", "alias_match"]


class BrandOut(BaseModel):
    id: uuid.UUID
    name: str
    normalized_name: str
    description: str | None
    website: str | None
    canonical_domain: str | None
    logo_url: str | None
    country_code: str | None
    is_active: bool
    discovery_method: str
    verification_state: str = "curated"  # curated | provisional (auto, article evidence only) | website_verified
    industries: list[TermOut]
    business_models: list[TermOut]
    aliases: list[str]
    created_at: datetime
    updated_at: datetime


class BrandWriteOut(BrandOut):
    """Create/update response: also lists looser matches for a human to review (never merged)."""

    possible_duplicates: list[PossibleDuplicate] = []


# --- sources ---------------------------------------------------------------------------------


class SourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    homepage_url: PublicUrl
    source_type: SourceType
    source_url: PublicUrl
    language: LanguageCode = "en"
    country_code: CountryCode | None = None
    description: Description | None = None
    priority: int = Field(default=50, ge=0, le=100, strict=True)
    is_active: bool = True
    industries: TermKeys = []


class SourceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    homepage_url: PublicUrl | None = None
    source_type: SourceType | None = None
    source_url: PublicUrl | None = None
    language: LanguageCode | None = None
    country_code: CountryCode | None = None
    description: Description | None = None
    priority: int | None = Field(default=None, ge=0, le=100, strict=True)
    is_active: bool | None = None
    industries: TermKeys | None = None

    @field_validator("name", "homepage_url", "source_type", "source_url", "language", "priority",
                     "is_active", "industries")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("May be omitted but not null")
        return value


class SourceOut(BaseModel):
    id: uuid.UUID
    name: str
    homepage_url: str
    source_type: str
    source_url: str
    normalized_source_url: str
    language: str
    country_code: str | None
    description: str | None
    priority: int
    is_active: bool
    origin: str
    industries: list[TermOut]
    created_at: datetime
    updated_at: datetime


# --- pagination ------------------------------------------------------------------------------


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int
