"""Typed tool inputs and the candidate submission. Every model-produced argument is validated
here before anything runs; unknown fields are rejected (extra='forbid')."""

from __future__ import annotations

import uuid
from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agents.signals import SIGNAL_TYPES
from app.taxonomy import CATEGORY_IDS

REF_PATTERN = r"^[ASW][0-9]{1,3}$"  # A=stored article, W=fetched webpage, S=search result


class ToolInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str | None = Field(default=None, max_length=200,
                               description="One short sentence: why this action (no step-by-step reasoning)")


class GetCreatorDemandIn(ToolInput):
    pass


class SearchBrandsIn(ToolInput):
    query: str = Field(min_length=1, max_length=100, description="Brand name, alias, domain or industry key")
    limit: int = Field(default=5, ge=1, le=10)


class DateRange(ToolInput):
    date_from: date | None = None
    date_to: date | None = None

    @model_validator(mode="after")
    def _order(self) -> DateRange:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must be on or before date_to")
        return self


class SearchArticlesIn(DateRange):
    query: str | None = Field(default=None, min_length=2, max_length=200, description="Keywords (any may match)")
    brand_id: uuid.UUID | None = Field(default=None, description="Only articles linked to this brand")
    similar_to_ref: str | None = Field(default=None, pattern=REF_PATTERN,
                                       description="An article ref (A…) from this run: nearest neighbours by embedding")
    limit: int = Field(default=5, ge=1, le=10)

    @model_validator(mode="after")
    def _needs_filter(self) -> SearchArticlesIn:
        if not (self.query or self.brand_id or self.similar_to_ref):
            raise ValueError("give at least one of query, brand_id or similar_to_ref")
        return self


class SearchEventsIn(DateRange):
    brand_id: uuid.UUID | None = None
    query: str | None = Field(default=None, min_length=2, max_length=200)
    limit: int = Field(default=5, ge=1, le=10)


class GetRecentSourceArticlesIn(ToolInput):
    source_id: uuid.UUID
    limit: int = Field(default=5, ge=1, le=10)


class FetchRssIn(ToolInput):
    source_id: uuid.UUID


class SearchWebIn(ToolInput):
    query: str = Field(min_length=3, max_length=200)
    k: int = Field(default=5, ge=1, le=5)


class FetchWebpageIn(ToolInput):
    url: str = Field(min_length=8, max_length=2048)


class EvidenceCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    ref: str = Field(pattern=REF_PATTERN, description="Evidence ref issued by a tool in this run")
    excerpt: str = Field(min_length=10, max_length=300, description="Verbatim quote from that evidence")
    supports: str = Field(min_length=5, max_length=300, description="Which part of the observed fact it supports")


class CandidateSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    brand_id: uuid.UUID | None = Field(default=None, description="Registered brand id returned by search_brands")
    proposed_brand_name: str | None = Field(default=None, min_length=2, max_length=120,
                                            description="Brand name as written in the evidence, if not registered")
    proposed_brand_website: str | None = Field(default=None, max_length=300)
    title: str = Field(min_length=5, max_length=200)
    observed_fact: str = Field(min_length=10, max_length=1000,
                               description="Only what the evidence states, no speculation")
    signal_type: str
    opportunity_hypothesis: str = Field(min_length=10, max_length=600,
                                        description="Why this MIGHT matter to creators (an inference, not a fact)")
    relevant_creator_categories: list[str] = Field(min_length=1, max_length=5)
    event_date: date | None = None
    existing_event_id: uuid.UUID | None = Field(default=None, description="Event id from search_events, if this "
                                                                          "is more evidence for it")
    evidence: list[EvidenceCitation] = Field(min_length=1, max_length=5)

    @field_validator("signal_type")
    @classmethod
    def _signal(cls, value: str) -> str:
        if value not in SIGNAL_TYPES:
            raise ValueError(f"unknown signal_type; allowed: {', '.join(SIGNAL_TYPES)}")
        return value

    @field_validator("relevant_creator_categories")
    @classmethod
    def _categories(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - CATEGORY_IDS)
        if unknown:
            raise ValueError(f"unknown creator categories {unknown}; allowed: {', '.join(sorted(CATEGORY_IDS))}")
        return sorted(set(value))

    @model_validator(mode="after")
    def _identity(self) -> CandidateSubmission:
        if not self.brand_id and not self.proposed_brand_name:
            raise ValueError("give brand_id (registered brand) or proposed_brand_name")
        refs = [e.ref for e in self.evidence]
        if len(refs) != len(set(refs)):
            raise ValueError("each evidence ref may be cited once")
        return self


class SubmitDiscoveryCandidateIn(ToolInput):
    candidate: CandidateSubmission


class FinishIn(ToolInput):
    outcome: str = Field(pattern=r"^no_finding$", description="Always 'no_finding' (submitting ends the run itself)")
    summary: str = Field(min_length=10, max_length=500, description="Concise reason for stopping")
