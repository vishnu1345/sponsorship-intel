"""SQLAlchemy ORM models.

Tenancy rule: every tenant-owned table has a non-null `user_id` FK to `users.id`,
and every query for private data filters on the authenticated user's id.
Shared platform data (brands, public signals, public embeddings) will not.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint("email = lower(email)", name="ck_users_email_lowercase"),
        CheckConstraint(
            "(terms_accepted_at IS NULL) = (terms_version IS NULL)",
            name="ck_users_terms_fields_together",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    hashed_password: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # Account-level acceptance of the platform terms; both set by the server together.
    terms_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    terms_version: Mapped[str | None] = mapped_column(Text)

    def __repr__(self) -> str:  # never include the hash
        return f"User(id={self.id!s})"


class Note(TimestampMixin, Base):
    """Temporary tenant-owned model demonstrating isolation."""

    __tablename__ = "notes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE", name="fk_notes_user_id_users"), nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)


IG_HANDLE_PATTERN = r"^[a-z0-9._]{1,30}$"
AUDIENCE_SIZE_MAX = 2_147_483_647  # PostgreSQL INTEGER upper bound


class CreatorProfile(TimestampMixin, Base):
    """One-to-one with users (UNIQUE user_id). Tenant-owned.

    `ig_handle` and `audience_size` are SELF-REPORTED and unverified until a verified
    Instagram integration exists, so `ig_handle` is deliberately not globally unique.
    Category ids are validated against app.taxonomy by the API (authoritative); the DB
    enforces structural rules only, so the taxonomy can grow without a migration.
    """

    __tablename__ = "creator_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_creator_profiles_user_id"),
        CheckConstraint("audience_size >= 0", name="ck_creator_profiles_audience_size_nonneg"),
        CheckConstraint("cardinality(categories) >= 1", name="ck_creator_profiles_categories_nonempty"),
        CheckConstraint(
            "char_length(display_name) BETWEEN 1 AND 100",
            name="ck_creator_profiles_display_name_length",
        ),
        CheckConstraint(
            f"ig_handle ~ '{IG_HANDLE_PATTERN}'", name="ck_creator_profiles_ig_handle_format"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE", name="fk_creator_profiles_user_id_users"),
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    categories: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    audience_size: Mapped[int] = mapped_column(Integer, nullable=False)
    ig_handle: Mapped[str] = mapped_column(Text, nullable=False)
    onboarding_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))



# =============================================================================================
# Shared platform data: brand & source registry (Phase 4).
# These tables intentionally have NO user_id: they are not tenant-owned. Future creator-specific
# data about brands (saved brands, recommendations, outreach, deals) goes in separate
# tenant-owned tables that reference these by id.
# =============================================================================================

CLASSIFICATION_TYPES = ("industry", "business_model")
BRAND_DISCOVERY_METHODS = ("manual", "seed")
SOURCE_ORIGINS = ("manual", "seed")
SOURCE_TYPES = ("rss", "news_website", "brand_website", "sitemap", "press_release", "public_api")
LANGUAGE_CODE_PATTERN = r"^[a-z]{2}(-[A-Z]{2})?$"


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class BrandTaxonomyTerm(TimestampMixin, Base):
    """Brand classification vocabulary (industries and business models).

    Rows are reference data managed by Alembic migrations (stable `key`, display `label`).
    Separate from creator content categories (app/taxonomy.py) by design.
    """

    __tablename__ = "brand_taxonomy_terms"
    __table_args__ = (
        UniqueConstraint("classification_type", "key", name="uq_brand_taxonomy_terms_type_key"),
        # Target of the composite FK from source_industries (enforces "industry only").
        UniqueConstraint("id", "classification_type", name="uq_brand_taxonomy_terms_id_type"),
        CheckConstraint(_in_list("classification_type", CLASSIFICATION_TYPES), name="ck_brand_taxonomy_terms_type"),
        CheckConstraint("key ~ '^[a-z0-9_]{1,64}$'", name="ck_brand_taxonomy_terms_key_format"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    classification_type: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")


brand_classifications = Table(
    "brand_classifications",
    Base.metadata,
    Column("brand_id", UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE",
                                                     name="fk_brand_classifications_brand_id_brands"), nullable=False),
    Column("term_id", UUID(as_uuid=True), ForeignKey("brand_taxonomy_terms.id", ondelete="RESTRICT",
                                                    name="fk_brand_classifications_term_id_terms"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("brand_id", "term_id", name="pk_brand_classifications"),
    Index("ix_brand_classifications_term_id", "term_id"),
)

source_industries = Table(
    "source_industries",
    Base.metadata,
    Column("source_id", UUID(as_uuid=True), ForeignKey("sources.id", ondelete="CASCADE",
                                                      name="fk_source_industries_source_id_sources"), nullable=False),
    Column("term_id", UUID(as_uuid=True), nullable=False),
    Column("classification_type", Text, nullable=False, server_default="industry"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("source_id", "term_id", name="pk_source_industries"),
    ForeignKeyConstraint(
        ["term_id", "classification_type"],
        ["brand_taxonomy_terms.id", "brand_taxonomy_terms.classification_type"],
        ondelete="RESTRICT",
        name="fk_source_industries_term_industry",
    ),
    CheckConstraint("classification_type = 'industry'", name="ck_source_industries_industry_only"),
    Index("ix_source_industries_term_id", "term_id"),
)


class Brand(TimestampMixin, Base):
    """A brand. Neither name nor domain alone is unique (parent companies, shared domains).

    Hard identity (DB-enforced): (normalized_name, canonical_domain-or-empty) is unique.
    Everything looser is only reported as a *possible* duplicate; nothing is auto-merged.
    """

    __tablename__ = "brands"
    __table_args__ = (
        CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="ck_brands_name_length"),
        CheckConstraint("char_length(normalized_name) >= 1", name="ck_brands_normalized_name_nonempty"),
        CheckConstraint(_in_list("discovery_method", BRAND_DISCOVERY_METHODS), name="ck_brands_discovery_method"),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="ck_brands_country_code_format"),
        Index("ix_brands_name", "name"),
        Index("ix_brands_normalized_name", "normalized_name"),
        Index("ix_brands_normalized_name_trgm", "normalized_name",
              postgresql_using="gin", postgresql_ops={"normalized_name": "gin_trgm_ops"}),
        Index("ix_brands_canonical_domain", "canonical_domain"),
        Index("uq_brands_identity", "normalized_name", text("COALESCE(canonical_domain, '')"), unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    website: Mapped[str | None] = mapped_column(Text)
    canonical_domain: Mapped[str | None] = mapped_column(Text)
    logo_url: Mapped[str | None] = mapped_column(Text)
    country_code: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    discovery_method: Mapped[str] = mapped_column(Text, nullable=False, server_default="manual")

    aliases: Mapped[list["BrandAlias"]] = relationship(
        back_populates="brand", cascade="all, delete-orphan", passive_deletes=True,
        lazy="selectin", order_by="BrandAlias.normalized_alias",
    )
    terms: Mapped[list[BrandTaxonomyTerm]] = relationship(
        secondary=brand_classifications, lazy="selectin", order_by=BrandTaxonomyTerm.sort_order,
    )


class BrandAlias(TimestampMixin, Base):
    __tablename__ = "brand_aliases"
    __table_args__ = (
        UniqueConstraint("brand_id", "normalized_alias", name="uq_brand_aliases_brand_alias"),
        CheckConstraint("char_length(alias) BETWEEN 1 AND 200", name="ck_brand_aliases_alias_length"),
        CheckConstraint("char_length(normalized_alias) >= 1", name="ck_brand_aliases_normalized_nonempty"),
        Index("ix_brand_aliases_normalized_alias", "normalized_alias"),
        Index("ix_brand_aliases_normalized_alias_trgm", "normalized_alias",
              postgresql_using="gin", postgresql_ops={"normalized_alias": "gin_trgm_ops"}),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE", name="fk_brand_aliases_brand_id_brands"),
        nullable=False,
    )
    alias: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_alias: Mapped[str] = mapped_column(Text, nullable=False)

    brand: Mapped[Brand] = relationship(back_populates="aliases")


class Source(TimestampMixin, Base):
    """A discovery source that future crawlers/agents may read. Registry only: nothing in
    this phase fetches these URLs. Identity: (source_type, normalized_source_url)."""

    __tablename__ = "sources"
    __table_args__ = (
        UniqueConstraint("source_type", "normalized_source_url", name="uq_sources_type_url"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="ck_sources_name_length"),
        CheckConstraint(_in_list("source_type", SOURCE_TYPES), name="ck_sources_source_type"),
        CheckConstraint(_in_list("origin", SOURCE_ORIGINS), name="ck_sources_origin"),
        CheckConstraint("priority BETWEEN 0 AND 100", name="ck_sources_priority_range"),
        CheckConstraint(f"language ~ '{LANGUAGE_CODE_PATTERN}'", name="ck_sources_language_format"),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="ck_sources_country_code_format"),
        Index("ix_sources_source_type", "source_type"),
        Index("ix_sources_active_priority", "is_active", "priority"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    homepage_url: Mapped[str] = mapped_column(Text, nullable=False)
    source_type: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_source_url: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(Text, nullable=False, server_default="en")
    country_code: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="50")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    origin: Mapped[str] = mapped_column(Text, nullable=False, server_default="manual")

    industries: Mapped[list[BrandTaxonomyTerm]] = relationship(
        secondary=source_industries, lazy="selectin", order_by=BrandTaxonomyTerm.sort_order,
    )



# =============================================================================================
# Phase 5: RSS crawl pipeline (shared platform data; no user_id).
# Crawl state and run history live in their own tables, separate from source configuration.
# =============================================================================================

CRAWL_RUN_STATUSES = ("running", "success", "not_modified", "partial_failure", "failed")


class Article(Base):
    """A normalized feed entry. Identity = normalized_url (unique). Existing rows are never
    overwritten by later feed entries (INSERT ... ON CONFLICT DO NOTHING)."""

    __tablename__ = "articles"
    __table_args__ = (
        UniqueConstraint("normalized_url", name="uq_articles_normalized_url"),
        CheckConstraint("char_length(title) BETWEEN 1 AND 500", name="ck_articles_title_length"),
        CheckConstraint("summary IS NULL OR char_length(summary) <= 4000", name="ck_articles_summary_length"),
        CheckConstraint("char_length(url) <= 2048 AND char_length(normalized_url) <= 2048", name="ck_articles_url_length"),
        CheckConstraint("content_hash IS NULL OR content_hash ~ '^[0-9a-f]{64}$'", name="ck_articles_content_hash_format"),
        # source_id lookups use the leading column of this composite index (no separate source_id index).
        Index("ix_articles_source_id_published_at", "source_id", "published_at"),
        Index("ix_articles_published_at", "published_at"),
        Index("ix_articles_fetched_at", "fetched_at"),
        Index("ix_articles_content_hash", "content_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sources.id", ondelete="RESTRICT", name="fk_articles_source_id_sources"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    external_id: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SourceCrawlState(Base):
    """Per-source crawl bookkeeping (HTTP validators, health). One row per crawled source."""

    __tablename__ = "source_crawl_state"
    __table_args__ = (
        CheckConstraint("consecutive_failures >= 0", name="ck_source_crawl_state_failures_nonneg"),
    )

    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sources.id", ondelete="CASCADE", name="fk_source_crawl_state_source_id_sources"),
        primary_key=True,
    )
    etag: Mapped[str | None] = mapped_column(Text)
    last_modified: Mapped[str | None] = mapped_column(Text)  # raw HTTP-date, echoed back verbatim
    last_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_successful_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class CrawlRun(Base):
    """One attempt to crawl one source (history; never updated after it finishes)."""

    __tablename__ = "crawl_runs"
    __table_args__ = (
        CheckConstraint(_in_list("status", CRAWL_RUN_STATUSES), name="ck_crawl_runs_status"),
        CheckConstraint(
            "entries_found >= 0 AND articles_inserted >= 0 AND duplicates_skipped >= 0 AND invalid_entries >= 0",
            name="ck_crawl_runs_counts_nonneg",
        ),
        CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="ck_crawl_runs_finished_when_done"),
        Index("ix_crawl_runs_source_id_started_at", "source_id", "started_at"),
        Index("ix_crawl_runs_started_at", "started_at"),
        Index("ix_crawl_runs_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sources.id", ondelete="RESTRICT", name="fk_crawl_runs_source_id_sources"),
        nullable=False,
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    http_status: Mapped[int | None] = mapped_column(Integer)
    entries_found: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    articles_inserted: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    duplicates_skipped: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    invalid_entries: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_message: Mapped[str | None] = mapped_column(Text)
