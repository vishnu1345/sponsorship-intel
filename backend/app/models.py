"""SQLAlchemy ORM models.

Tenancy rule: every tenant-owned table has a non-null `user_id` FK to `users.id`,
and every query for private data filters on the authenticated user's id.
Shared platform data (brands, public signals, public embeddings) will not.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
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
    # Phase 14: server-controlled. Set ONLY by `python -m app.admin_cli` (never by any API); checked in the database
    # on every admin request (it is not a JWT claim, so revoking it takes effect immediately).
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # Phase 15D: explicit marker for synthetic / test accounts (set only by `python -m app.admin_cli`, never by the
    # API or inferred from the email). Synthetic creators are excluded from demand aggregates and quality metrics.
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # Private pilot: set at signup when PILOT_ALLOWED_EMAILS is configured (an invited pilot account).
    is_pilot: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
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
        CheckConstraint("content_description IS NULL OR char_length(content_description) <= 500",
                        name="ck_creator_profiles_content_description_length"),
        CheckConstraint("cardinality(keywords) <= 20", name="ck_creator_profiles_keywords_count"),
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
    # Phase 9 (optional, creator-provided, used only for this creator's own recommendations):
    content_description: Mapped[str | None] = mapped_column(Text)
    keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")



# =============================================================================================
# Shared platform data: brand & source registry (Phase 4).
# These tables intentionally have NO user_id: they are not tenant-owned. Future creator-specific
# data about brands (saved brands, recommendations, outreach, deals) goes in separate
# tenant-owned tables that reference these by id.
# =============================================================================================

CLASSIFICATION_TYPES = ("industry", "business_model")
BRAND_DISCOVERY_METHODS = ("manual", "seed", "auto")
# Phase 15A: curated = manual/seed entry; provisional = auto-registered from article evidence only;
# website_verified = auto-registered and its official website was verified.
BRAND_VERIFICATION_STATES = ("curated", "provisional", "website_verified")
SOURCE_ORIGINS = ("manual", "seed", "research")  # research: proposed by source discovery (inactive until enabled)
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


# 'simple' (no stemming, no stop words): brand names and descriptions are often non-English or proper nouns.
BRAND_FTS = "to_tsvector('simple'::regconfig, (name || ' '::text) || COALESCE(description, ''::text))"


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
        CheckConstraint(_in_list("verification_state", BRAND_VERIFICATION_STATES), name="ck_brands_verification_state"),
        CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="ck_brands_country_code_format"),
        Index("ix_brands_name", "name"),
        Index("ix_brands_normalized_name", "normalized_name"),
        Index("ix_brands_normalized_name_trgm", "normalized_name",
              postgresql_using="gin", postgresql_ops={"normalized_name": "gin_trgm_ops"}),
        Index("ix_brands_canonical_domain", "canonical_domain"),
        Index("ix_brands_fts", text(BRAND_FTS), postgresql_using="gin"),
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
    verification_state: Mapped[str] = mapped_column(Text, nullable=False, server_default="curated")
    # Phase 15C: set when this identity was consolidated into another brand (see brand_merges); the row stays.
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="SET NULL", name="fk_brands_merged_into"))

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
    # Phase 15C: per-source crawl options (operator configuration, validated in app.crawler.pages):
    # {"max_items": int, "fetch_full_text": bool, "link_pattern": str, "min_interval_seconds": int}
    crawl_config: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")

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
        # Phase 6 article processing state
        CheckConstraint(_in_list("processing_status", ("pending", "processing", "completed", "failed")),
                        name="ck_articles_processing_status"),
        CheckConstraint("processing_attempts >= 0", name="ck_articles_processing_attempts_nonneg"),
        Index("ix_articles_processing_queue", "processing_status", text("COALESCE(published_at, fetched_at)")),
        Index("ix_articles_effective_at", text("COALESCE(published_at, fetched_at)")),
        Index("ix_articles_normalized_title", "normalized_title"),
        # Phase 7: full-text search for the discovery agent's search_articles tool
        Index("ix_articles_fts", text("to_tsvector('english'::regconfig, (title || ' '::text) || COALESCE(summary, ''::text))"),
              postgresql_using="gin"),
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

    # --- processing state (Phase 6; the crawler never sets these: server defaults apply) ---
    processing_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    processing_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    processing_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_error: Mapped[str | None] = mapped_column(Text)
    processing_version: Mapped[str | None] = mapped_column(Text)
    normalized_title: Mapped[str | None] = mapped_column(Text)  # app.normalization.normalize_name(title)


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
    # Phase 15C health detail (last attempt): sanitized error and HTTP status; Retry-After honoured until
    last_error: Mapped[str | None] = mapped_column(Text)
    last_http_status: Mapped[int | None] = mapped_column(Integer)
    rate_limited_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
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



# =============================================================================================
# Phase 6: article processing (embeddings, duplicate links, entities, brand links, event
# candidates). Shared platform data: no user_id anywhere.
# =============================================================================================

EMBEDDING_DIMENSIONS = 384
# Phase 8: the embedding version whose vectors get an HNSW index (see EmbeddingVersion). Versions are
# registered rows; a new version that should be indexed needs a migration adding its partial index.
HNSW_VERSION_ID = 2
HNSW_PARAMS = {"m": 16, "ef_construction": 64}
DUPLICATE_MATCH_TYPES = ("exact_content", "exact_title", "semantic_candidate")
ENTITY_TYPES = ("organization", "product", "brand")
ENTITY_SOURCE_FIELDS = ("title", "summary", "content")  # content: extracted full text (Phase 15C)
EXTRACTION_METHODS = ("spacy_ner", "known_brand_matcher", "agent_evidence")  # 15E: verified agent citation
ENTITY_RESOLUTIONS = ("linked", "ambiguous", "unresolved")
BRAND_LINK_METHODS = ("exact_name", "alias")
# candidate: Phase 6 grouping, unreviewed. accepted / rejected: human review (Phase 9). Only accepted events
# can become creator-facing leads; expiry is computed (expires_at / freshness), never a stored status.
EVENT_STATUSES = ("candidate", "accepted", "rejected")
# Phase 15B: single_source = one article with a strong classified signal established the event (app.signals).
EVENT_ORIGINS = ("article_grouping", "discovery_candidate", "single_source")
EVENT_DATE_SOURCES = ("reviewer", "discovery_evidence", "article_evidence")
# Phase 15B: who set the current status. manual = a reviewer (sticky: automation never changes it);
# auto_policy = the versioned eligibility policy (re-evaluated when evidence changes).
EVENT_REVIEW_SOURCES = ("manual", "auto_policy", "discovery_candidate")
EVIDENCE_CONFIDENCES = ("high", "medium", "low")


class ArticleEmbedding(Base):
    """One embedding per (article, model, revision). Vectors from different models/revisions
    are never compared (every similarity query filters on model_name + model_revision)."""

    __tablename__ = "article_embeddings"
    __table_args__ = (
        UniqueConstraint("article_id", "model_name", "model_revision", name="uq_article_embeddings_article_model"),
        CheckConstraint(f"dimensions = {EMBEDDING_DIMENSIONS}", name="ck_article_embeddings_dimensions"),
        CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name="ck_article_embeddings_input_hash_format"),
        Index("ix_article_embeddings_model", "model_name", "model_revision"),
        Index("ix_article_embeddings_version", "embedding_version_id"),
        # Approximate (HNSW) index for the multilingual version only: a partial index per vector space,
        # so the graph never mixes vectors of different models. Other versions are searched exactly.
        Index(f"ix_article_embeddings_hnsw_v{HNSW_VERSION_ID}", "embedding", postgresql_using="hnsw",
              postgresql_with=HNSW_PARAMS, postgresql_ops={"embedding": "vector_cosine_ops"},
              postgresql_where=text(f"embedding_version_id = {HNSW_VERSION_ID}")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    article_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_article_embeddings_article_id_articles"),
        nullable=False,
    )
    model_name: Mapped[str] = mapped_column(Text, nullable=False)
    model_revision: Mapped[str] = mapped_column(Text, nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS), nullable=False)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)  # sha256(model, revision, exact input text)
    embedding_version_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("embedding_versions.id", ondelete="RESTRICT", name="fk_article_embeddings_version"),
        nullable=False,
    )
    pipeline_version: Mapped[str] = mapped_column(Text, nullable=False)  # input construction version
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ArticleDuplicateLink(Base):
    """Non-destructive duplicate relationship. article_id = the article whose processing found
    the match; related_article_id = the earlier-processed article. One row per unordered pair
    (strongest match type wins); self-links impossible."""

    __tablename__ = "article_duplicate_links"
    __table_args__ = (
        CheckConstraint("article_id <> related_article_id", name="ck_article_duplicate_links_no_self"),
        CheckConstraint(_in_list("match_type", DUPLICATE_MATCH_TYPES), name="ck_article_duplicate_links_match_type"),
        CheckConstraint("similarity_score IS NULL OR (similarity_score >= -1 AND similarity_score <= 1.000001)",
                        name="ck_article_duplicate_links_score_range"),
        Index("uq_article_duplicate_links_pair", text("LEAST(article_id, related_article_id)"),
              text("GREATEST(article_id, related_article_id)"), unique=True),
        Index("ix_article_duplicate_links_related", "related_article_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    article_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_article_duplicate_links_article_id"),
        nullable=False,
    )
    related_article_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_article_duplicate_links_related_id"),
        nullable=False,
    )
    match_type: Mapped[str] = mapped_column(Text, nullable=False)
    similarity_score: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ArticleEntity(Base):
    """An entity mention in an article's normalized title or summary. Offsets index into that
    stored field, so `field[start_offset:end_offset] == name`. No confidence column: neither
    spaCy's NER nor the phrase matcher yields calibrated probabilities."""

    __tablename__ = "article_entities"
    __table_args__ = (
        CheckConstraint(_in_list("entity_type", ENTITY_TYPES), name="ck_article_entities_type"),
        CheckConstraint(_in_list("source_field", ENTITY_SOURCE_FIELDS), name="ck_article_entities_source_field"),
        CheckConstraint(_in_list("extraction_method", EXTRACTION_METHODS), name="ck_article_entities_method"),
        CheckConstraint(_in_list("resolution", ENTITY_RESOLUTIONS), name="ck_article_entities_resolution"),
        CheckConstraint("start_offset IS NULL OR (start_offset >= 0 AND end_offset > start_offset)",
                        name="ck_article_entities_offsets"),
        CheckConstraint("(resolution = 'linked') = (brand_id IS NOT NULL)", name="ck_article_entities_linked_brand"),
        CheckConstraint("(resolution = 'ambiguous') = (candidate_brand_ids IS NOT NULL)",
                        name="ck_article_entities_ambiguous_candidates"),
        UniqueConstraint("article_id", "source_field", "start_offset", "end_offset", "extraction_method", "entity_type",
                         name="uq_article_entities_mention", postgresql_nulls_not_distinct=True),
        Index("ix_article_entities_normalized_name", "normalized_name"),
        Index("ix_article_entities_brand_id", "brand_id"),
        Index("ix_article_entities_resolution", "resolution"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    article_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_article_entities_article_id_articles"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_name: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    spacy_label: Mapped[str | None] = mapped_column(Text)  # raw NER label (ORG, PRODUCT); NULL for the matcher
    source_field: Mapped[str] = mapped_column(Text, nullable=False)
    start_offset: Mapped[int | None] = mapped_column(Integer)
    end_offset: Mapped[int | None] = mapped_column(Integer)
    extraction_method: Mapped[str] = mapped_column(Text, nullable=False)
    resolution: Mapped[str] = mapped_column(Text, nullable=False)
    brand_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="RESTRICT", name="fk_article_entities_brand_id_brands"),
    )
    candidate_brand_ids: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(UUID(as_uuid=True)))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ArticleBrand(Base):
    """Article <-> brand (many-to-many). evidence_entity_id points at the mention that caused
    the link (NOT NULL, cascades with it), so every link is traceable to article text."""

    __tablename__ = "article_brands"
    __table_args__ = (
        UniqueConstraint("article_id", "brand_id", name="uq_article_brands_article_brand"),
        CheckConstraint(_in_list("link_method", BRAND_LINK_METHODS), name="ck_article_brands_link_method"),
        Index("ix_article_brands_brand_id", "brand_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    article_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_article_brands_article_id_articles"),
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="RESTRICT", name="fk_article_brands_brand_id_brands"),
        nullable=False,
    )
    link_method: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("article_entities.id", ondelete="CASCADE", name="fk_article_brands_evidence_entity_id"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Event(TimestampMixin, Base):
    """Brand event. origin article_grouping: Phase 6 candidate (>= 2 articles about one brand that look like the
    same announcement; name/description copied verbatim from the representative article). origin
    discovery_candidate: created when a reviewer accepts a Phase 7 discovery candidate (title/observed fact
    as reviewed). Not a sponsorship opportunity unless accepted (status) and eligible (app.matching)."""

    __tablename__ = "events"
    __table_args__ = (
        CheckConstraint(_in_list("status", EVENT_STATUSES), name="ck_events_status"),
        CheckConstraint(_in_list("origin", EVENT_ORIGINS), name="ck_events_origin"),
        CheckConstraint("last_seen_at >= first_seen_at", name="ck_events_seen_order"),
        CheckConstraint("origin <> 'article_grouping' OR (representative_article_id IS NOT NULL "
                        "AND embedding_model IS NOT NULL AND embedding_model_revision IS NOT NULL)",
                        name="ck_events_grouping_fields"),
        CheckConstraint("signal_type IS NULL OR signal_type ~ '^[a-z][a-z0-9_]{1,49}$'",
                        name="ck_events_signal_type_format"),
        CheckConstraint("status <> 'accepted' OR (signal_type IS NOT NULL AND reviewed_at IS NOT NULL)",
                        name="ck_events_accepted_reviewed"),
        CheckConstraint("NOT creator_collaboration_confirmed OR status = 'accepted'",
                        name="ck_events_confirmed_accepted"),
        CheckConstraint("(event_date IS NULL) = (event_date_source IS NULL)", name="ck_events_date_source"),
        CheckConstraint("event_date_source IS NULL OR " + _in_list("event_date_source", EVENT_DATE_SOURCES),
                        name="ck_events_date_source_values"),
        CheckConstraint("min_audience_size IS NULL OR min_audience_size >= 0", name="ck_events_min_audience"),
        CheckConstraint("review_source IS NULL OR " + _in_list("review_source", EVENT_REVIEW_SOURCES),
                        name="ck_events_review_source"),
        CheckConstraint("evidence_confidence IS NULL OR " + _in_list("evidence_confidence", EVIDENCE_CONFIDENCES),
                        name="ck_events_evidence_confidence"),
        CheckConstraint("origin <> 'single_source' OR (representative_article_id IS NOT NULL "
                        "AND embedding_model IS NOT NULL AND embedding_model_revision IS NOT NULL)",
                        name="ck_events_single_source_fields"),
        Index("ix_events_needs_evaluation", "id", postgresql_where=text("needs_evaluation")),
        UniqueConstraint("id", "brand_id", name="uq_events_id_brand"),  # composite FK target
        Index("ix_events_brand_first_seen", "brand_id", "first_seen_at"),
        Index("ix_events_status", "status"),
        CheckConstraint("audience IS NULL OR audience IN ('consumer', 'business', 'mixed', 'unknown')",
                        name="ck_events_audience"),
        CheckConstraint("marketing_relevance IS NULL OR marketing_relevance IN ('direct', 'plausible', 'unlikely')",
                        name="ck_events_marketing_relevance"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="RESTRICT", name="fk_events_brand_id_brands"), nullable=False,
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="candidate")
    representative_article_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="RESTRICT", name="fk_events_representative_article_id"),
    )
    embedding_model: Mapped[str | None] = mapped_column(Text)
    embedding_model_revision: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Phase 9: provenance and human review. Every value below is entered by a reviewer from evidence (or copied
    # from a reviewed discovery candidate); nothing is inferred by a model.
    origin: Mapped[str] = mapped_column(Text, nullable=False, server_default="article_grouping")
    signal_type: Mapped[str | None] = mapped_column(Text)
    event_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # known date of the event itself
    event_date_source: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # explicit deadline / campaign end
    creator_collaboration_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    has_unresolved_information: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    min_audience_size: Mapped[int | None] = mapped_column(Integer)  # explicit brand requirement in the evidence
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_notes: Mapped[str | None] = mapped_column(Text)
    # Phase 15B: automatic classification and eligibility (app.signals). observed_fact is a VERBATIM excerpt of a
    # supporting article; explicit_open_call means that excerpt is an explicit public call for creators (observed,
    # NOT reviewer-confirmed: creator_collaboration_confirmed stays reviewer-only).
    review_source: Mapped[str | None] = mapped_column(Text)
    evidence_confidence: Mapped[str | None] = mapped_column(Text)
    decision_reasons: Mapped[list | None] = mapped_column(JSONB)
    policy_version: Mapped[str | None] = mapped_column(Text)
    observed_fact: Mapped[str | None] = mapped_column(Text)
    brand_role: Mapped[str | None] = mapped_column(Text)
    classification_method: Mapped[str | None] = mapped_column(Text)
    explicit_open_call: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    needs_evaluation: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Phase 15C: who the activity is for (consumer | business | mixed | unknown) and whether it is plausible creator
    # marketing activity (direct | plausible | unlikely), derived from the evidence text with versioned rules.
    audience: Mapped[str | None] = mapped_column(Text)
    marketing_relevance: Mapped[str | None] = mapped_column(Text)
    relevance_reasons: Mapped[list | None] = mapped_column(JSONB)


class EventArticle(Base):
    """Supporting article of an event. brand_id is denormalized (composite FK to events) so an
    article can support at most one event per brand."""

    __tablename__ = "event_articles"
    __table_args__ = (
        PrimaryKeyConstraint("event_id", "article_id", name="pk_event_articles"),
        UniqueConstraint("brand_id", "article_id", name="uq_event_articles_brand_article"),
        ForeignKeyConstraint(["event_id", "brand_id"], ["events.id", "events.brand_id"], ondelete="CASCADE",
                             name="fk_event_articles_event_brand"),
        Index("ix_event_articles_article_id", "article_id"),
    )

    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    article_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_event_articles_article_id"),
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_representative: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    similarity_to_representative: Mapped[float | None] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())



# =============================================================================================
# Phase 7: outbound discovery agent (run history, execution trace, candidates, evidence).
# Shared platform data: no user_id. Agent output is never a verified brand, event or sponsorship.
# =============================================================================================

AGENT_TYPES = ("outbound_discovery", "research_task")
AGENT_RUN_STATUSES = ("pending", "running", "completed", "no_finding", "budget_exhausted", "failed")
AGENT_STEP_TYPES = ("tool_call", "invalid_output", "finish")
AGENT_STEP_STATUSES = ("ok", "error", "rejected", "budget_exceeded", "duplicate_call")
CANDIDATE_STATUSES = ("pending_review", "accepted", "rejected", "duplicate", "routed",
                      "corroborated", "not_corroborated")  # 15E: routed = to the pipeline; corroboration settled by grouping
CANDIDATE_FINDING_KINDS = ("new_event", "existing_event_evidence")
CANDIDATE_BRAND_RESOLUTIONS = ("existing", "proposed", "ambiguous")
EVIDENCE_TYPES = ("stored_article", "webpage", "search_result")


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(_in_list("agent_type", AGENT_TYPES), name="ck_agent_runs_agent_type"),
        CheckConstraint(_in_list("status", AGENT_RUN_STATUSES), name="ck_agent_runs_status"),
        CheckConstraint("(status IN ('pending', 'running')) = (finished_at IS NULL)", name="ck_agent_runs_finished"),
        CheckConstraint("tool_call_count >= 0 AND model_call_count >= 0 AND invalid_output_count >= 0",
                        name="ck_agent_runs_counts_nonneg"),
        Index("ix_agent_runs_started_at", "started_at"),
        Index("ix_agent_runs_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_type: Mapped[str] = mapped_column(Text, nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    search_provider: Mapped[str] = mapped_column(Text, nullable=False)
    budgets: Mapped[dict] = mapped_column(JSONB, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    termination_reason: Mapped[str | None] = mapped_column(Text)
    decision_summary: Mapped[str | None] = mapped_column(Text)  # concise final rationale, no reasoning trace
    tool_call_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    model_call_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    invalid_output_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    estimated_cost: Mapped[float | None] = mapped_column(Numeric(12, 6))  # NULL: local inference, no cost
    error_message: Mapped[str | None] = mapped_column(Text)


class AgentToolCall(Base):
    """Execution trace: one row per model decision (tool call, invalid output or finish)."""

    __tablename__ = "agent_tool_calls"
    __table_args__ = (
        UniqueConstraint("agent_run_id", "sequence", name="uq_agent_tool_calls_run_sequence"),
        CheckConstraint(_in_list("step_type", AGENT_STEP_TYPES), name="ck_agent_tool_calls_step_type"),
        CheckConstraint(_in_list("status", AGENT_STEP_STATUSES), name="ck_agent_tool_calls_status"),
        CheckConstraint("sequence >= 1 AND duration_ms >= 0", name="ck_agent_tool_calls_bounds"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="CASCADE", name="fk_agent_tool_calls_agent_run_id"),
        nullable=False,
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    step_type: Mapped[str] = mapped_column(Text, nullable=False)
    tool_name: Mapped[str | None] = mapped_column(Text)
    arguments: Mapped[dict | None] = mapped_column(JSONB)  # sanitized, bounded
    rationale: Mapped[str | None] = mapped_column(Text)  # model's one-line stated reason (bounded)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    result_summary: Mapped[str | None] = mapped_column(Text)  # bounded; never full external content
    evidence_refs: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DiscoveryCandidate(TimestampMixin, Base):
    """Agent-proposed finding awaiting human review. Never a verified event or sponsorship."""

    __tablename__ = "discovery_candidates"
    __table_args__ = (
        CheckConstraint(_in_list("status", CANDIDATE_STATUSES), name="ck_discovery_candidates_status"),
        CheckConstraint(_in_list("finding_kind", CANDIDATE_FINDING_KINDS), name="ck_discovery_candidates_finding_kind"),
        CheckConstraint(_in_list("brand_resolution", CANDIDATE_BRAND_RESOLUTIONS),
                        name="ck_discovery_candidates_brand_resolution"),
        CheckConstraint("signal_type ~ '^[a-z][a-z0-9_]{1,49}$'", name="ck_discovery_candidates_signal_type_format"),
        CheckConstraint("(brand_resolution = 'existing') = (brand_id IS NOT NULL)",
                        name="ck_discovery_candidates_brand_link"),
        CheckConstraint("brand_id IS NOT NULL OR proposed_brand_name IS NOT NULL",
                        name="ck_discovery_candidates_brand_identity"),
        CheckConstraint("cardinality(relevant_creator_categories) >= 1", name="ck_discovery_candidates_categories"),
        CheckConstraint("char_length(title) BETWEEN 5 AND 200", name="ck_discovery_candidates_title_length"),
        CheckConstraint("char_length(observed_fact) BETWEEN 10 AND 1000", name="ck_discovery_candidates_fact_length"),
        CheckConstraint("char_length(opportunity_hypothesis) BETWEEN 10 AND 600",
                        name="ck_discovery_candidates_hypothesis_length"),
        # Sponsorship intent is only ever confirmed by a human reviewer accepting the candidate.
        CheckConstraint("NOT sponsorship_confirmed OR status = 'accepted'", name="ck_discovery_candidates_confirmed"),
        CheckConstraint("dedup_key ~ '^[0-9a-f]{64}$'", name="ck_discovery_candidates_dedup_key_format"),
        # One live candidate per finding identity (concurrent runs cannot both insert it).
        Index("uq_discovery_candidates_dedup_key", "dedup_key", unique=True,
              postgresql_where=text("status <> 'rejected'")),
        Index("ix_discovery_candidates_brand_id", "brand_id"),
        Index("ix_discovery_candidates_status_created", "status", "created_at"),
        Index("ix_discovery_candidates_agent_run_id", "agent_run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="RESTRICT", name="fk_discovery_candidates_agent_run_id"),
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="RESTRICT", name="fk_discovery_candidates_brand_id"),
    )
    brand_resolution: Mapped[str] = mapped_column(Text, nullable=False)
    possible_brand_ids: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(UUID(as_uuid=True)))
    proposed_brand_name: Mapped[str | None] = mapped_column(Text)
    proposed_brand_normalized_name: Mapped[str | None] = mapped_column(Text)
    proposed_brand_website: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    observed_fact: Mapped[str] = mapped_column(Text, nullable=False)
    signal_type: Mapped[str] = mapped_column(Text, nullable=False)
    opportunity_hypothesis: Mapped[str] = mapped_column(Text, nullable=False)
    relevant_creator_categories: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    sponsorship_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending_review")
    finding_kind: Mapped[str] = mapped_column(Text, nullable=False)
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="SET NULL", name="fk_discovery_candidates_event_id"),
    )
    event_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dedup_key: Mapped[str] = mapped_column(Text, nullable=False)
    validation_notes: Mapped[str | None] = mapped_column(Text)  # what the application checked/adjusted
    review_notes: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DiscoveryEvidence(Base):
    """Provenance for a candidate. Every row comes from a tool result obtained in the run
    (agent_tool_call_id); excerpts are verified verbatim against the retrieved text."""

    __tablename__ = "discovery_evidence"
    __table_args__ = (
        CheckConstraint(_in_list("evidence_type", EVIDENCE_TYPES), name="ck_discovery_evidence_type"),
        CheckConstraint("excerpt IS NULL OR char_length(excerpt) <= 500", name="ck_discovery_evidence_excerpt_length"),
        UniqueConstraint("candidate_id", "normalized_url", name="uq_discovery_evidence_candidate_url"),
        Index("ix_discovery_evidence_normalized_url", "normalized_url"),
        Index("ix_discovery_evidence_article_id", "article_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("discovery_candidates.id", ondelete="CASCADE",
                                       name="fk_discovery_evidence_candidate_id"), nullable=False,
    )
    agent_tool_call_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_tool_calls.id", ondelete="SET NULL",
                                       name="fk_discovery_evidence_agent_tool_call_id"),
    )
    article_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="SET NULL", name="fk_discovery_evidence_article_id"),
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sources.id", ondelete="SET NULL", name="fk_discovery_evidence_source_id"),
    )
    evidence_type: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str] = mapped_column(Text, nullable=False)
    source_title: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    excerpt: Mapped[str | None] = mapped_column(Text)
    supports_claim: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


# =============================================================================================
# Phase 8: niche taxonomy, embedding versions, brand/niche embeddings. Shared platform data.
# =============================================================================================

EMBEDDING_VERSION_STATUSES = ("candidate", "active", "retired")
BRAND_NICHE_METHODS = ("manual", "seed", "auto_inferred")
NICHE_SLUG_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"


class EmbeddingVersion(Base):
    """One vector space: (model, revision). Exactly one version is `active`: it is the space the
    processor writes duplicate/event decisions in and the space search queries are compared with.
    `candidate` versions are being backfilled and validated; `retired` ones keep their vectors for
    rollback until purged. Thresholds are per version (calibrated for that model), required to activate."""

    __tablename__ = "embedding_versions"
    __table_args__ = (
        UniqueConstraint("key", name="uq_embedding_versions_key"),
        UniqueConstraint("model_name", "model_revision", name="uq_embedding_versions_model"),
        CheckConstraint("key ~ '^[a-z0-9][a-z0-9._-]{1,62}$'", name="ck_embedding_versions_key_format"),
        CheckConstraint(_in_list("status", EMBEDDING_VERSION_STATUSES), name="ck_embedding_versions_status"),
        CheckConstraint(f"dimensions = {EMBEDDING_DIMENSIONS}", name="ck_embedding_versions_dimensions"),
        CheckConstraint("duplicate_similarity_threshold IS NULL OR "
                        "(duplicate_similarity_threshold > 0 AND duplicate_similarity_threshold <= 1)",
                        name="ck_embedding_versions_duplicate_threshold"),
        CheckConstraint("event_similarity_threshold IS NULL OR "
                        "(event_similarity_threshold > 0 AND event_similarity_threshold <= 1)",
                        name="ck_embedding_versions_event_threshold"),
        CheckConstraint("status <> 'active' OR (duplicate_similarity_threshold IS NOT NULL "
                        "AND event_similarity_threshold IS NOT NULL AND activated_at IS NOT NULL)",
                        name="ck_embedding_versions_active_ready"),
        Index("uq_embedding_versions_one_active", "status", unique=True, postgresql_where=text("status = 'active'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    model_name: Mapped[str] = mapped_column(Text, nullable=False)
    model_revision: Mapped[str] = mapped_column(Text, nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="candidate")
    duplicate_similarity_threshold: Mapped[float | None] = mapped_column(Float)
    event_similarity_threshold: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Niche(TimestampMixin, Base):
    """Fine-grained, hierarchical content/market niche (e.g. Beauty > Skincare > Organic Skincare).
    Distinct from creator content categories (app/taxonomy.py), brand industries and business models
    (brand_taxonomy_terms) and seasonal contexts (not stored as niches). Cycles are refused by the
    trigger `trg_niches_no_cycle` (migration 0007) and by app.niches."""

    __tablename__ = "niches"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_niches_slug"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 100", name="ck_niches_name_length"),
        CheckConstraint(f"slug ~ '{NICHE_SLUG_PATTERN}' AND char_length(slug) <= 80", name="ck_niches_slug_format"),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_niches_not_own_parent"),
        CheckConstraint("description IS NULL OR char_length(description) <= 1000", name="ck_niches_description_length"),
        CheckConstraint("cardinality(keywords) <= 30", name="ck_niches_keywords_count"),
        Index("ix_niches_parent_id", "parent_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("niches.id", ondelete="RESTRICT", name="fk_niches_parent_id_niches"),
    )
    keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")


class BrandNiche(Base):
    """Brand <-> niche association: curated (manual/seed) or `auto_inferred` by Phase 15A keyword rules over article
    evidence (provenance in brand_enrichments). Never created from embedding similarity."""

    __tablename__ = "brand_niches"
    __table_args__ = (
        PrimaryKeyConstraint("brand_id", "niche_id", name="pk_brand_niches"),
        CheckConstraint(_in_list("assignment_method", BRAND_NICHE_METHODS), name="ck_brand_niches_method"),
        Index("ix_brand_niches_niche_id", "niche_id"),
    )

    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE", name="fk_brand_niches_brand_id_brands"),
        nullable=False,
    )
    niche_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("niches.id", ondelete="RESTRICT", name="fk_brand_niches_niche_id_niches"),
        nullable=False,
    )
    assignment_method: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _entity_embedding_args(table: str, owner: str, hnsw: bool) -> tuple:
    args = [
        UniqueConstraint(f"{owner}_id", "embedding_version_id", name=f"uq_{table}_{owner}_version"),
        CheckConstraint(f"dimensions = {EMBEDDING_DIMENSIONS}", name=f"ck_{table}_dimensions"),
        CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name=f"ck_{table}_input_hash_format"),
        Index(f"ix_{table}_version", "embedding_version_id"),
    ]
    if hnsw:
        args.append(Index(f"ix_{table}_hnsw_v{HNSW_VERSION_ID}", "embedding", postgresql_using="hnsw",
                          postgresql_with=HNSW_PARAMS, postgresql_ops={"embedding": "vector_cosine_ops"},
                          postgresql_where=text(f"embedding_version_id = {HNSW_VERSION_ID}")))
    return tuple(args)


class _EntityEmbeddingMixin:
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    model_name: Mapped[str] = mapped_column(Text, nullable=False)
    model_revision: Mapped[str] = mapped_column(Text, nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS), nullable=False)
    input_text: Mapped[str] = mapped_column(Text, nullable=False)  # exactly what was embedded (before model truncation)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)  # sha256(model, revision, input_text)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False)  # input longer than the model's limit
    pipeline_version: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BrandEmbedding(_EntityEmbeddingMixin, Base):
    __tablename__ = "brand_embeddings"
    __table_args__ = _entity_embedding_args("brand_embeddings", "brand", hnsw=True)

    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE", name="fk_brand_embeddings_brand_id_brands"),
        nullable=False,
    )
    embedding_version_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("embedding_versions.id", ondelete="RESTRICT", name="fk_brand_embeddings_version"),
        nullable=False,
    )


class NicheEmbedding(_EntityEmbeddingMixin, Base):
    """Exact search only: the taxonomy has tens to hundreds of rows, so a sequential scan is
    cheaper than maintaining an approximate index."""

    __tablename__ = "niche_embeddings"
    __table_args__ = _entity_embedding_args("niche_embeddings", "niche", hnsw=False)

    niche_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("niches.id", ondelete="CASCADE", name="fk_niche_embeddings_niche_id_niches"),
        nullable=False,
    )
    embedding_version_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("embedding_versions.id", ondelete="RESTRICT", name="fk_niche_embeddings_version"),
        nullable=False,
    )


class EventEmbedding(_EntityEmbeddingMixin, Base):
    """Phase 9: one embedding per accepted event and version (brand, signal, title, reviewed fact, article titles).
    Exact scans only: accepted events are few."""

    __tablename__ = "event_embeddings"
    __table_args__ = _entity_embedding_args("event_embeddings", "event", hnsw=False)

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE", name="fk_event_embeddings_event_id_events"),
        nullable=False,
    )
    embedding_version_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("embedding_versions.id", ondelete="RESTRICT", name="fk_event_embeddings_version"),
        nullable=False,
    )


class EventIntentScore(Base):
    """Phase 9: creator-independent brand intent score of an event, per scoring version (computed once per
    matching run and reused for every creator). Shared platform data."""

    __tablename__ = "event_intent_scores"
    __table_args__ = (
        PrimaryKeyConstraint("event_id", "scoring_version", name="pk_event_intent_scores"),
        CheckConstraint("intent_score >= 0 AND intent_score <= 100", name="ck_event_intent_scores_range"),
    )

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE", name="fk_event_intent_scores_event_id"),
        nullable=False,
    )
    scoring_version: Mapped[str] = mapped_column(Text, nullable=False)
    intent_score: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False)
    breakdown: Mapped[dict] = mapped_column(JSONB, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# =============================================================================================
# Phase 9: personalized matching. TENANT-OWNED private data: every table below belongs to one creator
# profile (and through it to one user). Never exposed by shared search or agent tools.
# =============================================================================================

LEAD_STATUSES = ("active", "saved", "dismissed", "expired", "withdrawn")
LEAD_TIERS = ("high", "medium", "low")
LEAD_FEEDBACK_ACTIONS = ("save", "unsave", "dismiss", "restore", "relevant", "not_relevant", "unsure",
                         "clear_relevance", "set_outcome")
# Phase 13: lead_feedback rows carry a kind. action = save/unsave/dismiss/restore; relevance = recommendation relevance
# (value NULL = cleared); outcome = what happened with the opportunity. Relevance (was the RECOMMENDATION good?) and
# outcome (how did OUTREACH go?) are separate concepts and never derive from each other.
FEEDBACK_KINDS = ("action", "relevance", "outcome")
OPPORTUNITY_OUTCOMES = ("not_pursued", "awaiting_response", "no_response", "brand_declined", "positive_response",
                        "deal_secured", "other")
FEEDBACK_REASONS = ("niche_mismatch", "audience_mismatch", "outdated_opportunity", "incorrect_brand_information",
                    "unsuitable_contact", "budget_mismatch", "other")
FEEDBACK_SOURCES = ("creator_reported", "platform_verified")
RELEVANCE_FEEDBACK = ("relevant", "not_relevant", "unsure")
MATCHING_RUN_STATUSES = ("running", "completed", "partial", "failed")


class CreatorNiche(Base):
    """Niches a creator selected for themselves (never assigned from embeddings)."""

    __tablename__ = "creator_niches"
    __table_args__ = (
        PrimaryKeyConstraint("creator_profile_id", "niche_id", name="pk_creator_niches"),
        Index("ix_creator_niches_niche_id", "niche_id"),
    )

    creator_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("creator_profiles.id", ondelete="CASCADE", name="fk_creator_niches_creator"),
        nullable=False,
    )
    niche_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("niches.id", ondelete="RESTRICT", name="fk_creator_niches_niche"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class CreatorEmbedding(Base):
    """Private creator profile embedding. The input text is NOT stored (only its hash), so no copy of the
    creator's description leaves the profile row."""

    __tablename__ = "creator_embeddings"
    __table_args__ = (
        UniqueConstraint("creator_profile_id", "embedding_version_id", name="uq_creator_embeddings_creator_version"),
        CheckConstraint(f"dimensions = {EMBEDDING_DIMENSIONS}", name="ck_creator_embeddings_dimensions"),
        CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name="ck_creator_embeddings_input_hash_format"),
        Index("ix_creator_embeddings_version", "embedding_version_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    creator_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("creator_profiles.id", ondelete="CASCADE",
                                       name="fk_creator_embeddings_creator"), nullable=False,
    )
    embedding_version_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("embedding_versions.id", ondelete="RESTRICT", name="fk_creator_embeddings_version"),
        nullable=False,
    )
    model_name: Mapped[str] = mapped_column(Text, nullable=False)
    model_revision: Mapped[str] = mapped_column(Text, nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS), nullable=False)
    input_hash: Mapped[str] = mapped_column(Text, nullable=False)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False)
    pipeline_version: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Lead(TimestampMixin, Base):
    """A personalized, explainable recommendation of one accepted event for one creator. Ownership is the
    creator profile (-> user); the brand is pinned to the event's brand by a composite FK."""

    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("creator_id", "event_id", name="uq_leads_creator_event"),
        UniqueConstraint("id", "creator_id", name="uq_leads_id_creator"),  # composite FK target (feedback)
        ForeignKeyConstraint(["event_id", "brand_id"], ["events.id", "events.brand_id"], ondelete="CASCADE",
                             name="fk_leads_event_brand"),
        CheckConstraint(_in_list("status", LEAD_STATUSES), name="ck_leads_status"),
        CheckConstraint(_in_list("tier", LEAD_TIERS), name="ck_leads_tier"),
        CheckConstraint("relevance_feedback IS NULL OR " + _in_list("relevance_feedback", RELEVANCE_FEEDBACK),
                        name="ck_leads_relevance_feedback"),
        CheckConstraint("outcome IS NULL OR " + _in_list("outcome", OPPORTUNITY_OUTCOMES), name="ck_leads_outcome"),
        CheckConstraint("intent_score BETWEEN 0 AND 100 AND compatibility_score BETWEEN 0 AND 100 "
                        "AND freshness_score BETWEEN 0 AND 100 AND score BETWEEN 0 AND 100", name="ck_leads_score_ranges"),
        CheckConstraint("last_scored_at >= first_matched_at", name="ck_leads_scored_order"),
        Index("ix_leads_creator_status_score", "creator_id", "status", text("score DESC"), "id"),
        Index("ix_leads_creator_score", "creator_id", text("score DESC"), "id"),
        Index("ix_leads_event_id", "event_id"),
        Index("ix_leads_brand_id", "brand_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    creator_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("creator_profiles.id", ondelete="CASCADE", name="fk_leads_creator_id"),
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="RESTRICT", name="fk_leads_brand_id"), nullable=False,
    )
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    intent_score: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False)
    compatibility_score: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False)
    freshness_score: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False)
    score: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False)
    tier: Mapped[str] = mapped_column(Text, nullable=False)
    score_breakdown: Mapped[dict] = mapped_column(JSONB, nullable=False)
    scoring_version: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="active")
    status_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    relevance_feedback: Mapped[str | None] = mapped_column(Text)
    feedback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(Text)  # Phase 13: current creator-reported outcome (history in lead_feedback)
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Phase 14: persistent 'seen' state, independent of CRM stage, feedback, notifications and matching re-scores.
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_matched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_scored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # set ONLY on real delivery


class LeadFeedback(Base):
    """Append-only history of creator actions on their own leads (a repeated identical action adds no row)."""

    __tablename__ = "lead_feedback"
    __table_args__ = (
        ForeignKeyConstraint(["lead_id", "creator_id"], ["leads.id", "leads.creator_id"], ondelete="CASCADE",
                             name="fk_lead_feedback_lead_creator"),
        CheckConstraint(_in_list("action", LEAD_FEEDBACK_ACTIONS), name="ck_lead_feedback_action"),
        CheckConstraint(_in_list("kind", FEEDBACK_KINDS), name="ck_lead_feedback_kind"),
        CheckConstraint(_in_list("source", FEEDBACK_SOURCES), name="ck_lead_feedback_source"),
        CheckConstraint("kind <> 'outcome' OR value IS NOT NULL", name="ck_lead_feedback_outcome_value"),
        CheckConstraint("note IS NULL OR char_length(note) <= 1000", name="ck_lead_feedback_note_len"),
        CheckConstraint("cardinality(reason_codes) <= 4", name="ck_lead_feedback_reasons_max"),
        Index("ix_lead_feedback_lead_created", "lead_id", "created_at"),
        Index("ix_lead_feedback_creator_id", "creator_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lead_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    # --- Phase 13 (all nullable/defaulted so earlier rows stay valid; they have no snapshot) ---
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="action")
    value: Mapped[str | None] = mapped_column(Text)  # relevance value / outcome value
    reason_codes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")
    note: Mapped[str | None] = mapped_column(Text)  # PRIVATE to the creator; never shown to anyone else
    source: Mapped[str] = mapped_column(Text, nullable=False, server_default="creator_reported")
    # The recommendation AS THE CREATOR SAW IT: score, tier, scoring version, breakdown, lead status, CRM stage.
    score_snapshot: Mapped[dict | None] = mapped_column(JSONB)


LLM_USAGE_PURPOSES = ("research_agent", "signals", "enrichment", "recruitment", "youtube")


class LLMUsage(Base):
    """Phase 15E: hosted-LLM metering per quota day (midnight PT), provider, model and purpose. Holds counts only:
    no prompts, outputs or identifiers. Daily limits are enforced from these rows (app.agents.llm.usage)."""
    __tablename__ = "llm_usage"
    __table_args__ = (
        PrimaryKeyConstraint("day", "provider", "model", "purpose"),
        CheckConstraint(_in_list("purpose", LLM_USAGE_PURPOSES), name="ck_llm_usage_purpose"),
        CheckConstraint("requests >= 0 AND input_tokens >= 0 AND output_tokens >= 0 AND failures >= 0 "
                        "AND rate_limited >= 0 AND quota_refusals >= 0 AND timed_calls >= 0",
                        name="ck_llm_usage_non_negative"),
    )
    day: Mapped[date] = mapped_column(Date)
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    purpose: Mapped[str] = mapped_column(Text)
    requests: Mapped[int] = mapped_column(Integer, server_default="0")
    input_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    output_tokens: Mapped[int] = mapped_column(BigInteger, server_default="0")
    failures: Mapped[int] = mapped_column(Integer, server_default="0")
    rate_limited: Mapped[int] = mapped_column(Integer, server_default="0")
    quota_refusals: Mapped[int] = mapped_column(Integer, server_default="0")
    latency_ms_total: Mapped[int] = mapped_column(BigInteger, server_default="0")
    latency_ms_max: Mapped[int] = mapped_column(Integer, server_default="0")
    timed_calls: Mapped[int] = mapped_column(Integer, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


CREATOR_MATCH_REQUEST_STATUSES = ("pending", "running", "done", "failed")
CREATOR_MATCH_REASONS = ("onboarding", "profile", "matching_profile", "admin")


class CreatorMatchRequest(Base):
    """Phase 15D: persistent, coalesced request to (re)match one creator after onboarding or a relevant profile
    change. Written in the same transaction as the profile change (no lost request on crash); at most one pending
    row per creator (rapid edits update it); processed asynchronously by the matching worker with a lease.
    Holds only ids, reason codes and a hash of the matching-relevant fields: no profile content."""

    __tablename__ = "creator_match_requests"
    __table_args__ = (
        CheckConstraint(_in_list("status", CREATOR_MATCH_REQUEST_STATUSES), name="ck_creator_match_requests_status"),
        CheckConstraint("attempts >= 0", name="ck_creator_match_requests_attempts"),
        CheckConstraint("(status IN ('pending', 'running')) = (finished_at IS NULL)",
                        name="ck_creator_match_requests_finished"),
        Index("uq_creator_match_requests_pending", "creator_profile_id", unique=True,
              postgresql_where=text("status = 'pending'")),
        Index("ix_creator_match_requests_due", "not_before", postgresql_where=text("status = 'pending'")),
        Index("ix_creator_match_requests_creator", "creator_profile_id", "requested_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    creator_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("creator_profiles.id", ondelete="CASCADE", name="fk_creator_match_requests_creator"),
        nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    reasons: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")
    profile_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)  # sha256 of matching-relevant fields
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    edits: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")  # coalesced changes
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    matching_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("matching_runs.id", ondelete="SET NULL", name="fk_creator_match_requests_run"))
    result: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MatchingRun(Base):
    """History of matching jobs. Counts and sanitized error summaries only (no creator content)."""

    __tablename__ = "matching_runs"
    __table_args__ = (
        CheckConstraint(_in_list("status", MATCHING_RUN_STATUSES), name="ck_matching_runs_status"),
        CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="ck_matching_runs_finished"),
        Index("ix_matching_runs_started_at", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    trigger: Mapped[str] = mapped_column(Text, nullable=False)  # scheduled | manual | creator | event
    scope: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    scoring_version: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_version_id: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    eligible_events: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    creators_selected: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    creators_processed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    candidates_retrieved: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    leads_created: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    leads_updated: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    excluded_ineligible: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    leads_expired: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    leads_withdrawn: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    embeddings_generated: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_summary: Mapped[str | None] = mapped_column(Text)


# ---------------------------------------------------------------------------------------------------- Phase 10
# Shared brand contact registry (platform data, no creator ownership) and the tenant-owned creator CRM.
# Vocabularies live in app/contacts/config.py and app/crm.py (single source of truth); the CHECKs mirror them.
CONTACT_TYPES = ("email", "contact_form", "partnership_page", "instagram", "linkedin", "other_url")
CONTACT_DEPARTMENTS = ("influencer_partnerships", "brand_partnerships", "marketing", "public_relations",
                       "business_development", "general_inquiries", "customer_support", "unknown")
CONTACT_SOURCE_KINDS = ("official_website", "official_partnership_page", "public_professional_profile",
                        "other_public_source")
CONTACT_DISCOVERY_METHODS = ("manual", "seed")
CONTACT_VERIFICATION_STATUSES = ("unverified", "source_verified", "stale", "invalid")
CRM_STAGES = ("new", "researching", "contacted", "awaiting_reply", "interested", "not_interested", "closed")


class BrandContact(TimestampMixin, Base):
    """A PUBLIC business contact channel of a brand, with provenance. `source_verified` means the contact was
    observed at `source_url` on `last_verified_at`; it says nothing about deliverability, current employment,
    availability, sponsorship interest or permission to send unsolicited messages."""

    __tablename__ = "brand_contacts"
    __table_args__ = (
        UniqueConstraint("brand_id", "contact_type", "normalized_value", name="uq_brand_contacts_brand_channel"),
        CheckConstraint(_in_list("contact_type", CONTACT_TYPES), name="ck_brand_contacts_type"),
        CheckConstraint(_in_list("department", CONTACT_DEPARTMENTS), name="ck_brand_contacts_department"),
        CheckConstraint("source_kind IS NULL OR " + _in_list("source_kind", CONTACT_SOURCE_KINDS),
                        name="ck_brand_contacts_source_kind"),
        CheckConstraint(_in_list("discovery_method", CONTACT_DISCOVERY_METHODS), name="ck_brand_contacts_discovery"),
        CheckConstraint(_in_list("verification_status", CONTACT_VERIFICATION_STATUSES),
                        name="ck_brand_contacts_verification"),
        CheckConstraint("verification_status <> 'source_verified' OR (source_url IS NOT NULL "
                        "AND last_verified_at IS NOT NULL)", name="ck_brand_contacts_verified_provenance"),
        CheckConstraint("char_length(contact_value) BETWEEN 3 AND 2048", name="ck_brand_contacts_value_length"),
        CheckConstraint("contact_name IS NULL OR char_length(contact_name) BETWEEN 1 AND 200",
                        name="ck_brand_contacts_name_length"),
        CheckConstraint("job_title IS NULL OR char_length(job_title) BETWEEN 1 AND 200",
                        name="ck_brand_contacts_title_length"),
        CheckConstraint("description IS NULL OR char_length(description) <= 1000",
                        name="ck_brand_contacts_description_length"),
        CheckConstraint("admin_notes IS NULL OR char_length(admin_notes) <= 2000", name="ck_brand_contacts_notes_length"),
        Index("ix_brand_contacts_brand_active", "brand_id", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE"),
                                                nullable=False)
    contact_type: Mapped[str] = mapped_column(Text, nullable=False)
    contact_value: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_value: Mapped[str] = mapped_column(Text, nullable=False)
    department: Mapped[str] = mapped_column(Text, nullable=False, server_default="unknown")
    contact_name: Mapped[str | None] = mapped_column(Text)
    job_title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(Text)
    source_kind: Mapped[str | None] = mapped_column(Text)
    discovery_method: Mapped[str] = mapped_column(Text, nullable=False, server_default="manual")
    verification_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="unverified")
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    admin_notes: Mapped[str | None] = mapped_column(Text)  # internal; never returned to creators


class CreatorBrandRelationship(TimestampMixin, Base):
    """Tenant-owned CRM relationship of one creator with one brand (shared by all of the creator's leads for that
    brand: leads join on (creator_id, brand_id)). Created lazily; never touched by the matching worker."""

    __tablename__ = "creator_brand_relationships"
    __table_args__ = (
        UniqueConstraint("creator_id", "brand_id", name="uq_creator_brand_relationships_pair"),
        UniqueConstraint("id", "creator_id", name="uq_creator_brand_relationships_id_creator"),
        CheckConstraint(_in_list("crm_stage", CRM_STAGES), name="ck_creator_brand_relationships_stage"),
        CheckConstraint("last_contacted_at IS NULL OR (first_contacted_at IS NOT NULL "
                        "AND last_contacted_at >= first_contacted_at)", name="ck_creator_brand_relationships_contacts"),
        CheckConstraint("contact_source IS NULL OR contact_source = 'creator_reported'",
                        name="ck_creator_brand_relationships_contact_source"),
        CheckConstraint("(first_contacted_at IS NULL) = (contact_source IS NULL)",
                        name="ck_creator_brand_relationships_contact_source_set"),
        Index("ix_creator_brand_relationships_creator_stage", "creator_id", "crm_stage"),
        Index("ix_creator_brand_relationships_brand_id", "brand_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    creator_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("creator_profiles.id", ondelete="CASCADE"), nullable=False)
    brand_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("brands.id", ondelete="RESTRICT"),
                                                nullable=False)
    crm_stage: Mapped[str] = mapped_column(Text, nullable=False, server_default="new")
    first_contacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_contacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    contact_source: Mapped[str | None] = mapped_column(Text)  # creator_reported (the platform sends nothing)


class CrmStatusHistory(Base):
    __tablename__ = "crm_status_history"
    __table_args__ = (
        ForeignKeyConstraint(["relationship_id", "creator_id"],
                             ["creator_brand_relationships.id", "creator_brand_relationships.creator_id"],
                             ondelete="CASCADE", name="fk_crm_status_history_relationship"),
        CheckConstraint("previous_stage IS NULL OR " + _in_list("previous_stage", CRM_STAGES),
                        name="ck_crm_status_history_previous"),
        CheckConstraint(_in_list("new_stage", CRM_STAGES), name="ck_crm_status_history_new"),
        CheckConstraint("previous_stage IS DISTINCT FROM new_stage", name="ck_crm_status_history_changed"),
        CheckConstraint("actor IN ('creator')", name="ck_crm_status_history_actor"),
        CheckConstraint("change_source IN ('manual')", name="ck_crm_status_history_source"),
        CheckConstraint("reason IS NULL OR char_length(reason) <= 500", name="ck_crm_status_history_reason"),
        Index("ix_crm_status_history_relationship", "relationship_id", "created_at"),
        Index("ix_crm_status_history_creator", "creator_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    relationship_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    lead_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL"))
    previous_stage: Mapped[str | None] = mapped_column(Text)
    new_stage: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False, server_default="creator")
    change_source: Mapped[str] = mapped_column(Text, nullable=False, server_default="manual")
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class CreatorBrandNote(TimestampMixin, Base):
    """Private research note of a creator about a brand. Never used in search, embeddings, agents or LLM calls."""

    __tablename__ = "creator_brand_notes"
    __table_args__ = (
        ForeignKeyConstraint(["relationship_id", "creator_id"],
                             ["creator_brand_relationships.id", "creator_brand_relationships.creator_id"],
                             ondelete="CASCADE", name="fk_creator_brand_notes_relationship"),
        CheckConstraint("char_length(content) BETWEEN 1 AND 5000", name="ck_creator_brand_notes_length"),
        Index("ix_creator_brand_notes_relationship", "relationship_id", "created_at"),
        Index("ix_creator_brand_notes_creator", "creator_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    relationship_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    lead_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL"))
    content: Mapped[str] = mapped_column(Text, nullable=False)


# =============================================================================================
# Phase 11: digests, in-app notifications, delivery tracking and the transactional outbox.
# All tenant-owned (user_id, CASCADE). Selected opportunities are SNAPSHOTS: a digest keeps what was selected
# even if the lead is later re-scored, expired or deleted.
# =============================================================================================
DIGEST_FREQUENCIES = ("daily", "weekly", "disabled")
DELIVERY_CHANNELS = ("email", "in_app")
# pending: waiting to be sent; sending: handed to the provider (outcome not yet recorded); sent: accepted by the SMTP
# server; simulated: console provider, nothing left the system; delivered: persisted in-app; failed: definite
# failure after bounded retries; unknown: ambiguous outcome (may or may not have been delivered); cancelled: consent
# withdrawn before sending.
DELIVERY_STATUSES = ("pending", "sending", "sent", "simulated", "delivered", "failed", "unknown", "cancelled")
OUTBOX_STATUSES = ("pending", "claimed", "done", "failed", "cancelled")


class NotificationPreference(TimestampMixin, Base):
    __tablename__ = "notification_preferences"
    __table_args__ = (
        CheckConstraint(_in_list("digest_frequency", DIGEST_FREQUENCIES), name="ck_notification_preferences_frequency"),
        CheckConstraint("delivery_hour BETWEEN 0 AND 23", name="ck_notification_preferences_hour"),
        CheckConstraint("delivery_weekday BETWEEN 0 AND 6", name="ck_notification_preferences_weekday"),
        CheckConstraint("char_length(timezone) BETWEEN 1 AND 64", name="ck_notification_preferences_timezone"),
        Index("ix_notification_preferences_due", "next_digest_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE", name="fk_notification_preferences_user"),
        primary_key=True)
    digest_frequency: Mapped[str] = mapped_column(Text, nullable=False, server_default="weekly")
    email_opt_in: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    email_opted_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_consent_source: Mapped[str | None] = mapped_column(Text)  # settings | unsubscribe_link
    in_app_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    timezone: Mapped[str] = mapped_column(Text, nullable=False, server_default="Asia/Kolkata")
    delivery_hour: Mapped[int] = mapped_column(Integer, nullable=False, server_default="9")
    delivery_weekday: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")  # 0 = Monday
    next_digest_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # NULL: not scheduled yet


class Digest(Base):
    __tablename__ = "digests"
    __table_args__ = (
        UniqueConstraint("user_id", "scheduled_for", name="uq_digests_user_scheduled"),  # idempotent generation
        UniqueConstraint("id", "user_id", name="uq_digests_id_user"),
        CheckConstraint(_in_list("frequency", ("daily", "weekly")), name="ck_digests_frequency"),
        CheckConstraint("trigger IN ('scheduled', 'manual')", name="ck_digests_trigger"),
        CheckConstraint("item_count >= 1", name="ck_digests_not_empty"),
        Index("ix_digests_user_scheduled", "user_id", text("scheduled_for DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE", name="fk_digests_user"), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    frequency: Mapped[str] = mapped_column(Text, nullable=False)
    timezone: Mapped[str] = mapped_column(Text, nullable=False)
    trigger: Mapped[str] = mapped_column(Text, nullable=False, server_default="scheduled")
    item_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DigestItem(Base):
    __tablename__ = "digest_items"
    __table_args__ = (
        ForeignKeyConstraint(["digest_id", "user_id"], ["digests.id", "digests.user_id"], ondelete="CASCADE",
                             name="fk_digest_items_digest_user"),
        UniqueConstraint("digest_id", "position", name="uq_digest_items_position"),
        UniqueConstraint("digest_id", "brand_id", name="uq_digest_items_brand"),  # one lead per brand
        UniqueConstraint("digest_id", "lead_id", name="uq_digest_items_lead"),
        CheckConstraint("position >= 1", name="ck_digest_items_position"),
        Index("ix_digest_items_user", "user_id"),
        Index("ix_digest_items_lead", "lead_id", "notified_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    digest_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    lead_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("leads.id", ondelete="SET NULL"))
    brand_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)  # snapshot id, no FK
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)  # snapshot id, no FK
    score: Mapped[float] = mapped_column(Numeric(5, 2), nullable=False)
    fingerprint: Mapped[str] = mapped_column(Text, nullable=False)  # material-change hash (see selection.py)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # set by a qualifying delivery


class NotificationDelivery(TimestampMixin, Base):
    """Outcome of one channel for one digest. Email and in-app are tracked independently."""

    __tablename__ = "notification_deliveries"
    __table_args__ = (
        ForeignKeyConstraint(["digest_id", "user_id"], ["digests.id", "digests.user_id"], ondelete="CASCADE",
                             name="fk_notification_deliveries_digest_user"),
        UniqueConstraint("digest_id", "channel", name="uq_notification_deliveries_digest_channel"),
        UniqueConstraint("id", "user_id", name="uq_notification_deliveries_id_user"),
        CheckConstraint(_in_list("channel", DELIVERY_CHANNELS), name="ck_notification_deliveries_channel"),
        CheckConstraint(_in_list("status", DELIVERY_STATUSES), name="ck_notification_deliveries_status"),
        CheckConstraint("provider IS NULL OR provider IN ('console', 'smtp')", name="ck_notification_deliveries_provider"),
        Index("ix_notification_deliveries_user", "user_id", "created_at"),
        Index("ix_notification_deliveries_open", "status", postgresql_where=text("status IN ('pending', 'sending')")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    digest_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    provider: Mapped[str | None] = mapped_column(Text)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    message_id: Mapped[str | None] = mapped_column(Text)  # RFC 5322 Message-ID we generated (no recipient data)
    error_code: Mapped[str | None] = mapped_column(Text)  # short sanitized code, never provider text/addresses
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    counted_for_cooldown: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")


class NotificationOutbox(Base):
    """Transactional outbox: rows are inserted in the SAME transaction as the digest, then claimed atomically
    (FOR UPDATE SKIP LOCKED) by the worker. The delivery row records the outcome; this row drives the work."""

    __tablename__ = "notification_outbox"
    __table_args__ = (
        ForeignKeyConstraint(["delivery_id", "user_id"],
                             ["notification_deliveries.id", "notification_deliveries.user_id"], ondelete="CASCADE",
                             name="fk_notification_outbox_delivery_user"),
        UniqueConstraint("delivery_id", name="uq_notification_outbox_delivery"),
        CheckConstraint(_in_list("status", OUTBOX_STATUSES), name="ck_notification_outbox_status"),
        CheckConstraint("attempts >= 0 AND max_attempts >= 1", name="ck_notification_outbox_attempts"),
        Index("ix_notification_outbox_ready", "available_at", postgresql_where=text("status = 'pending'")),
        Index("ix_notification_outbox_claimed", "claimed_at", postgresql_where=text("status = 'claimed'")),
        Index("ix_notification_outbox_user", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    delivery_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="digest_email")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="3")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Notification(Base):
    """In-app notification (the dashboard bell). Plain text only; the frontend renders it as text."""

    __tablename__ = "notifications"
    __table_args__ = (
        ForeignKeyConstraint(["digest_id", "user_id"], ["digests.id", "digests.user_id"], ondelete="CASCADE",
                             name="fk_notifications_digest_user"),
        UniqueConstraint("digest_id", name="uq_notifications_digest"),
        CheckConstraint("kind IN ('digest')", name="ck_notifications_kind"),
        Index("ix_notifications_user_created", "user_id", text("created_at DESC"), "id"),
        Index("ix_notifications_user_unread", "user_id", postgresql_where=text("read_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE", name="fk_notifications_user"), nullable=False)
    digest_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default="digest")
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# =============================================================================================
# Phase 12: personalized pitch drafts. One CURRENT draft per lead (UNIQUE lead_id), tenant-owned (user_id) and bound
# to the lead's creator by a composite FK. Drafts are text for the creator to review, edit and send THEMSELVES: the
# platform sends nothing and a draft never changes CRM state.
# =============================================================================================
PITCH_GENERATION_STATUSES = ("generating", "succeeded", "failed")  # status of the LAST generation attempt
PITCH_METHODS = ("llm", "template")


class Pitch(TimestampMixin, Base):
    __tablename__ = "pitches"
    __table_args__ = (
        ForeignKeyConstraint(["lead_id", "creator_id"], ["leads.id", "leads.creator_id"], ondelete="CASCADE",
                             name="fk_pitches_lead_creator"),
        UniqueConstraint("lead_id", name="uq_pitches_lead"),  # one current pitch per lead
        CheckConstraint(_in_list("generation_status", PITCH_GENERATION_STATUSES), name="ck_pitches_status"),
        CheckConstraint("generation_method IS NULL OR " + _in_list("generation_method", PITCH_METHODS),
                        name="ck_pitches_method"),
        CheckConstraint("(subject IS NULL) = (body IS NULL)", name="ck_pitches_text_together"),
        CheckConstraint("generation_status <> 'succeeded' OR (subject IS NOT NULL AND generation_method IS NOT NULL)",
                        name="ck_pitches_succeeded_has_text"),
        CheckConstraint("subject IS NULL OR char_length(subject) BETWEEN 1 AND 200", name="ck_pitches_subject_len"),
        CheckConstraint("body IS NULL OR char_length(body) BETWEEN 1 AND 4000", name="ck_pitches_body_len"),
        CheckConstraint("revision >= 1", name="ck_pitches_revision"),
        Index("ix_pitches_user", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE", name="fk_pitches_user"), nullable=False)
    creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    lead_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    subject: Mapped[str | None] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    generation_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="generating")
    generation_method: Mapped[str | None] = mapped_column(Text)  # llm | template (of the current text)
    provider: Mapped[str | None] = mapped_column(Text)  # ollama | template
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    fallback_reason: Mapped[str | None] = mapped_column(Text)  # why a template was used instead of the model
    error_code: Mapped[str | None] = mapped_column(Text)  # last failed attempt (sanitized code; draft kept)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")  # optimistic concurrency
    creator_edited: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    generation_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # guards stale finishers
    generation_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    grounding: Mapped[dict | None] = mapped_column(JSONB)  # what the draft was based on (no creator contact data)


# =============================================================================================
# Phase 14: administrator audit log and PostgreSQL-backed admin jobs (shared platform data; no tenant ownership).
# =============================================================================================
ADMIN_JOB_KINDS = ("crawl", "rescore", "brand_discovery", "event_signals", "content_fetch", "research_plan")
ADMIN_JOB_STATUSES = ("queued", "running", "succeeded", "failed")


class AdminAuditLog(Base):
    """Append-only record of sensitive administrative actions. `details` holds changed field NAMES and ids, never
    secrets, passwords, tokens or free-text content."""

    __tablename__ = "admin_audit_log"
    __table_args__ = (Index("ix_admin_audit_log_created_at", text("created_at DESC")),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL", name="fk_admin_audit_log_actor"))
    actor_label: Mapped[str] = mapped_column(Text, nullable=False)  # admin email at the time, or "cli"
    action: Mapped[str] = mapped_column(Text, nullable=False)
    target_type: Mapped[str] = mapped_column(Text, nullable=False)
    target_id: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AdminJob(Base):
    """A manual job (crawl cycle / lead re-scoring) queued by an administrator and executed by the matching worker
    container's loop (rss-worker for `crawl`, matching-worker for `rescore`). At most ONE queued-or-running job per kind
    (partial unique index): the concurrency limit and the duplicate-request guard in one constraint."""

    __tablename__ = "admin_jobs"
    __table_args__ = (
        CheckConstraint(_in_list("kind", ADMIN_JOB_KINDS), name="ck_admin_jobs_kind"),
        CheckConstraint(_in_list("status", ADMIN_JOB_STATUSES), name="ck_admin_jobs_status"),
        CheckConstraint("(status IN ('succeeded', 'failed')) = (finished_at IS NOT NULL)", name="ck_admin_jobs_finished"),
        Index("uq_admin_jobs_one_active_per_kind", "kind", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
        Index("ix_admin_jobs_created_at", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    params: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL", name="fk_admin_jobs_requested_by"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    result: Mapped[dict | None] = mapped_column(JSONB)  # counts only
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)  # sanitized, <= 300 chars


# --------------------------------------------------------------------------- Phase 15A: automatic brand discovery
BRAND_CANDIDATE_STATUSES = ("pending", "uncertain", "rejected", "ambiguous", "registered", "matched_existing")
IDENTITY_VERIFICATION_STATES = ("unverified", "article_evidence", "multi_source")
WEBSITE_VERIFICATION_STATES = ("not_attempted", "unavailable", "verified", "not_found", "failed")
BRAND_ENRICHMENT_ATTRIBUTES = ("industry", "business_model", "niche", "alias", "description", "website")
BRAND_ENRICHMENT_METHODS = ("rule", "llm", "legal_suffix", "website")
BRAND_ENRICHMENT_STATUSES = ("inferred", "verified")


class BrandCandidate(TimestampMixin, Base):
    """A potential brand aggregated from unresolved article mentions (one row per normalized name; different names are
    never merged here). Decisions are deterministic, versioned (`policy_version`) and logged in brand_discovery_decisions.
    `score` is a rule-point total, NOT a probability."""

    __tablename__ = "brand_candidates"
    __table_args__ = (
        UniqueConstraint("normalized_name", name="uq_brand_candidates_normalized_name"),
        CheckConstraint(_in_list("status", BRAND_CANDIDATE_STATUSES), name="ck_brand_candidates_status"),
        CheckConstraint(_in_list("identity_verification", IDENTITY_VERIFICATION_STATES),
                        name="ck_brand_candidates_identity_verification"),
        CheckConstraint(_in_list("website_verification", WEBSITE_VERIFICATION_STATES),
                        name="ck_brand_candidates_website_verification"),
        CheckConstraint("char_length(normalized_name) BETWEEN 1 AND 200", name="ck_brand_candidates_name_length"),
        CheckConstraint("status NOT IN ('registered', 'matched_existing') OR brand_id IS NOT NULL",
                        name="ck_brand_candidates_resolved_brand"),
        Index("ix_brand_candidates_status", "status"),
        Index("ix_brand_candidates_brand_id", "brand_id"),
        Index("ix_brand_candidates_needs_evaluation", "next_attempt_at", postgresql_where=text("needs_evaluation")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    normalized_name: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    entity_type: Mapped[str] = mapped_column(Text, nullable=False, server_default="organization")
    mention_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    article_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    source_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    needs_evaluation: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    policy_version: Mapped[str | None] = mapped_column(Text)
    score: Mapped[int | None] = mapped_column(Integer)
    reasons: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")  # rule codes
    features: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    identity_verification: Mapped[str] = mapped_column(Text, nullable=False, server_default="unverified")
    website_verification: Mapped[str] = mapped_column(Text, nullable=False, server_default="not_attempted")
    website: Mapped[str | None] = mapped_column(Text)  # only a VERIFIED official website
    website_evidence: Mapped[dict | None] = mapped_column(JSONB)
    brand_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="SET NULL", name="fk_brand_candidates_brand_id_brands"))
    provenance: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)  # sanitized
    enriched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrandCandidateMention(Base):
    """Evidence link: an article_entities mention aggregated into a candidate (cascades with the mention)."""

    __tablename__ = "brand_candidate_mentions"
    __table_args__ = (
        UniqueConstraint("entity_id", name="uq_brand_candidate_mentions_entity"),
        Index("ix_brand_candidate_mentions_candidate_id", "candidate_id"),
        Index("ix_brand_candidate_mentions_article_id", "article_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brand_candidates.id", ondelete="CASCADE", name="fk_bcm_candidate"), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("article_entities.id", ondelete="CASCADE", name="fk_bcm_entity"), nullable=False)
    article_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_bcm_article"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BrandDiscoveryDecision(Base):
    """Append-only decision log: one row whenever a candidate's outcome (status, reasons or policy version) changes.
    `actor` is 'pipeline' or 'admin:<user id>'. Evidence holds ids and short quoted spans only."""

    __tablename__ = "brand_discovery_decisions"
    __table_args__ = (
        Index("ix_brand_discovery_decisions_candidate", "candidate_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brand_candidates.id", ondelete="CASCADE", name="fk_bdd_candidate"), nullable=False)
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[int | None] = mapped_column(Integer)
    reasons: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    brand_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # no FK: the log outlives brand edits
    actor: Mapped[str] = mapped_column(Text, nullable=False, server_default="pipeline")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BrandEnrichment(Base):
    """Provenance of automatically added brand metadata. `status='inferred'` = derived by rules/LLM from evidence, not a
    verified fact; `verified` = confirmed against a verified source (e.g. the official website)."""

    __tablename__ = "brand_enrichments"
    __table_args__ = (
        UniqueConstraint("brand_id", "attribute", "value", name="uq_brand_enrichments_value"),
        CheckConstraint(_in_list("attribute", BRAND_ENRICHMENT_ATTRIBUTES), name="ck_brand_enrichments_attribute"),
        CheckConstraint(_in_list("method", BRAND_ENRICHMENT_METHODS), name="ck_brand_enrichments_method"),
        CheckConstraint(_in_list("status", BRAND_ENRICHMENT_STATUSES), name="ck_brand_enrichments_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE", name="fk_brand_enrichments_brand"), nullable=False)
    attribute: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    method: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class InferenceCache(Base):
    """Cached local-LLM decisions keyed by sha256(task, model, input), so a decision is never recomputed."""

    __tablename__ = "inference_cache"

    cache_key: Mapped[str] = mapped_column(Text, primary_key=True)
    task: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    result: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PipelineState(Base):
    """Small persistent key/value state for background stages (e.g. the registry fingerprint last relinked)."""

    __tablename__ = "pipeline_state"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


# =============================================================================================
# Phase 15B: sponsorship signal classification per (article, linked brand) and event eligibility decisions.
# Shared platform data (no user_id). Quotes are verbatim excerpts of stored article fields (untrusted text).
# =============================================================================================

SIGNAL_STRENGTHS = ("strong", "moderate", "weak", "none")
BRAND_ROLES = ("primary", "co_primary", "partner", "parent", "agency", "publisher", "venue", "incidental")
SIGNAL_METHODS = ("rule", "llm")


class ArticleSignal(Base):
    """Classification of one linked (article, brand) pair: what commercial activity the article reports, which
    role the brand plays in it, and the verbatim excerpt that supports it."""

    __tablename__ = "article_signals"
    __table_args__ = (
        UniqueConstraint("article_id", "brand_id", name="uq_article_signals_article_brand"),
        CheckConstraint(_in_list("strength", SIGNAL_STRENGTHS), name="ck_article_signals_strength"),
        CheckConstraint(_in_list("brand_role", BRAND_ROLES), name="ck_article_signals_role"),
        CheckConstraint(_in_list("method", SIGNAL_METHODS), name="ck_article_signals_method"),
        CheckConstraint("signal_type IS NULL OR signal_type ~ '^[a-z][a-z0-9_]{1,49}$'",
                        name="ck_article_signals_signal_format"),
        CheckConstraint("signal_type IS NULL OR (quote IS NOT NULL AND quote_field IS NOT NULL)",
                        name="ck_article_signals_quote_required"),
        CheckConstraint("quote_field IS NULL OR quote_field IN ('title', 'summary', 'content')",
                        name="ck_article_signals_field"),
        Index("ix_article_signals_brand", "brand_id"),
        Index("ix_article_signals_needs", "id", postgresql_where=text("needs_classification")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    article_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_article_signals_article"),
        nullable=False)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE", name="fk_article_signals_brand"),
        nullable=False)
    signal_type: Mapped[str | None] = mapped_column(Text)
    signal_subtype: Mapped[str | None] = mapped_column(Text)
    strength: Mapped[str] = mapped_column(Text, nullable=False, server_default="none")
    brand_role: Mapped[str] = mapped_column(Text, nullable=False, server_default="incidental")
    method: Mapped[str] = mapped_column(Text, nullable=False, server_default="rule")
    explicit_open_call: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    quote: Mapped[str | None] = mapped_column(Text)
    quote_field: Mapped[str | None] = mapped_column(Text)
    quote_start: Mapped[int | None] = mapped_column(Integer)
    event_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reasons: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    features: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    policy_version: Mapped[str | None] = mapped_column(Text)
    input_hash: Mapped[str | None] = mapped_column(Text)
    needs_classification: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    classified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class EventDecision(Base):
    """Append-only history of event status decisions (pipeline policy or reviewer)."""

    __tablename__ = "event_decisions"
    __table_args__ = (Index("ix_event_decisions_event", "event_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE", name="fk_event_decisions_event"),
        nullable=False)
    previous_status: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    signal_type: Mapped[str | None] = mapped_column(Text)
    evidence_confidence: Mapped[str | None] = mapped_column(Text)
    reasons: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    policy_version: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(Text, nullable=False, server_default="pipeline")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())



# =============================================================================================
# Phase 15C: article content, research tasks, identity consolidation. Shared platform data.
# =============================================================================================

ARTICLE_CONTENT_STATUSES = ("pending", "fetched", "unavailable", "blocked", "failed", "skipped")
CONTENT_EXTRACTORS = ("jsonld", "paragraphs", "meta")


class ArticleContent(Base):
    """Full text extracted from the article's public page (bounded). The original title, summary, URL and
    publication date stay on `articles`; this is supplementary evidence. Never shown to creators in full."""

    __tablename__ = "article_contents"
    __table_args__ = (
        CheckConstraint(_in_list("status", ARTICLE_CONTENT_STATUSES), name="ck_article_contents_status"),
        CheckConstraint(f"extractor IS NULL OR {_in_list('extractor', CONTENT_EXTRACTORS)}",
                        name="ck_article_contents_extractor"),
        CheckConstraint("(status = 'fetched') = (text IS NOT NULL)", name="ck_article_contents_text_when_fetched"),
        CheckConstraint("attempts >= 0", name="ck_article_contents_attempts"),
        Index("ix_article_contents_due", "next_attempt_at", postgresql_where=text("status IN ('pending', 'failed')")),
        Index("ix_article_contents_unprocessed", "article_id",
              postgresql_where=text("status = 'fetched' AND processed_at IS NULL")),
    )

    article_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_article_contents_article"),
        primary_key=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    extractor: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text)
    text_chars: Mapped[int | None] = mapped_column(Integer)
    content_hash: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # content entities extracted
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


RESEARCH_TASK_KINDS = ("brand_discovery", "identity_resolution", "brand_enrichment", "event_investigation",
                       "opportunity_validation", "niche_discovery", "source_discovery")
RESEARCH_TASK_STATUSES = ("queued", "running", "succeeded", "no_finding", "failed", "cancelled", "skipped")
RESEARCH_TASK_ORIGINS = ("planner", "admin", "demand")


class ResearchTask(Base):
    """One bounded research workflow. Created by the planner (pipeline gaps, aggregated creator demand) or an
    admin; claimed with a lease by the research worker; ends in a terminal status. Subjects are ids of rows that
    exist (FKs) or a niche/category key; never creator identities."""

    __tablename__ = "research_tasks"
    __table_args__ = (
        CheckConstraint(_in_list("kind", RESEARCH_TASK_KINDS), name="ck_research_tasks_kind"),
        CheckConstraint(_in_list("status", RESEARCH_TASK_STATUSES), name="ck_research_tasks_status"),
        CheckConstraint(_in_list("origin", RESEARCH_TASK_ORIGINS), name="ck_research_tasks_origin"),
        CheckConstraint("priority BETWEEN 0 AND 100", name="ck_research_tasks_priority"),
        CheckConstraint("attempts >= 0", name="ck_research_tasks_attempts"),
        CheckConstraint("(status IN ('queued', 'running')) = (finished_at IS NULL)", name="ck_research_tasks_finished"),
        Index("uq_research_tasks_active_key", "dedup_key", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
        Index("ix_research_tasks_claim", "priority", "next_attempt_at", postgresql_where=text("status = 'queued'")),
        Index("ix_research_tasks_key_finished", "dedup_key", "finished_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="queued")
    origin: Mapped[str] = mapped_column(Text, nullable=False, server_default="planner")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="50")
    dedup_key: Mapped[str] = mapped_column(Text, nullable=False)
    brand_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE", name="fk_research_tasks_brand"))
    event_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE", name="fk_research_tasks_event"))
    params: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_runs.id", ondelete="SET NULL", name="fk_research_tasks_agent_run"))
    result: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[str | None] = mapped_column(Text)  # 'pipeline' or 'admin:<uuid>' (no names/emails)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrandMerge(Base):
    """Audit record of an identity consolidation: the merged brand stays (inactive, `merged_into_id` set), its
    names become aliases of the target, and every reference (articles, events, leads, CRM) is preserved."""

    __tablename__ = "brand_merges"
    __table_args__ = (
        CheckConstraint("source_brand_id <> target_brand_id", name="ck_brand_merges_distinct"),
        Index("ix_brand_merges_target", "target_brand_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE", name="fk_brand_merges_source"), nullable=False)
    target_brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE", name="fk_brand_merges_target"), nullable=False)
    method: Mapped[str] = mapped_column(Text, nullable=False)  # auto_domain | manual
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


# =============================================================================================
# Multi-Source Sponsorship Intelligence, phase 1 (MS1): unified evidence, sponsorship signals, observed
# relationships and the source-adapter state. Shared platform data (no user_id). These tables extend the
# article pipeline (articles stay the source of truth for news; evidence_records.article_id mirrors them) and
# NOTHING in matching/leads/notifications reads them: new signal types are not published to creators until an
# eligibility policy is validated (creator_eligibility stays 'not_evaluated'). Rows flagged is_synthetic are test
# fixtures: composite foreign keys keep them from ever linking to real rows, and they can never be eligible.
# =============================================================================================

from app.evidence.taxonomy import (  # noqa: E402  (vocabulary lives with the taxonomy; models only constrain it)
    ADAPTER_RUN_STATUSES,
    COMPENSATION_BASES,
    COMPENSATION_TYPES,
    AVAILABILITIES,
    CREATOR_ELIGIBILITY,
    EVIDENCE_QUALITIES,
    EVIDENCE_ROLES,
    EVIDENCE_SOURCE_TYPES,
    EVIDENCE_VERIFICATION,
    FRESHNESS_BASES,
    IDENTITY_STATUSES,
    PLATFORMS,
    RELATIONSHIP_TYPES,
    SIGNAL_CLASSES,
    SIGNAL_LIFECYCLES,
    SIGNAL_TYPES,
    SIGNAL_VERIFICATION,
)


class EvidenceRecord(Base):
    """One observation of a public item from any source (news article, brand page, video description, ad listing,
    creator report...). Identity = (source_type, identity_key) where identity_key is the external id or the
    normalized URL: re-observing the same item touches it (observation_count) instead of duplicating it.
    published_at is the source's own date and may be unknown (NULL); observed_at is when WE saw it. The two are
    never conflated. origin_evidence_id points at the earliest evidence this one copies (syndication/repost), which
    is how copies are kept from counting as independent corroboration."""

    __tablename__ = "evidence_records"
    __table_args__ = (
        UniqueConstraint("source_type", "identity_key", name="uq_evidence_records_identity"),
        UniqueConstraint("article_id", name="uq_evidence_records_article"),
        UniqueConstraint("id", "is_synthetic", name="uq_evidence_records_id_synthetic"),
        CheckConstraint(_in_list("source_type", EVIDENCE_SOURCE_TYPES), name="ck_evidence_records_source_type"),
        CheckConstraint(_in_list("verification_status", EVIDENCE_VERIFICATION), name="ck_evidence_records_verification"),
        CheckConstraint("content_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_evidence_records_fingerprint"),
        CheckConstraint("char_length(observed_text) <= 20000", name="ck_evidence_records_text_length"),
        CheckConstraint("title IS NULL OR char_length(title) <= 500", name="ck_evidence_records_title_length"),
        CheckConstraint("canonical_url IS NULL OR char_length(canonical_url) <= 2048", name="ck_evidence_records_url_length"),
        CheckConstraint("observation_count >= 1 AND revision >= 1", name="ck_evidence_records_counters"),
        CheckConstraint("last_observed_at >= observed_at", name="ck_evidence_records_observed_order"),
        CheckConstraint("origin_evidence_id IS NULL OR origin_evidence_id <> id", name="ck_evidence_records_origin_self"),
        Index("ix_evidence_records_fingerprint", "content_fingerprint"),
        Index("ix_evidence_records_publisher", "publisher_key"),
        Index("ix_evidence_records_origin", "origin_evidence_id"),
        Index("ix_evidence_records_observed_at", "observed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_type: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sources.id", ondelete="SET NULL", name="fk_evidence_records_source"))
    adapter_key: Mapped[str] = mapped_column(Text, nullable=False)
    external_id: Mapped[str | None] = mapped_column(Text)
    identity_key: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_url: Mapped[str | None] = mapped_column(Text)
    publisher_key: Mapped[str] = mapped_column(Text, nullable=False)  # who published it (domain or source key)
    title: Mapped[str | None] = mapped_column(Text)
    observed_text: Mapped[str] = mapped_column(Text, nullable=False)  # bounded, personal data scrubbed
    language: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # NULL = unknown
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observation_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    content_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    near_fingerprint: Mapped[int | None] = mapped_column(BigInteger)  # signed 64-bit simhash (heuristic)
    origin_evidence_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("evidence_records.id", ondelete="SET NULL", name="fk_evidence_records_origin"))
    provenance: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    verification_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="unverified")
    meta: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    article_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("articles.id", ondelete="CASCADE", name="fk_evidence_records_article"))
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SponsorshipSignal(Base):
    """An observed commercial/creator-marketing fact about a brand identity, supported by evidence (signal_evidence).
    The brand may be unresolved or ambiguous: those stay investigation candidates (brand_id NULL) and never attach to
    a registry brand automatically. Never a confirmed paid sponsorship unless the evidence says so explicitly."""

    __tablename__ = "sponsorship_signals"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_sponsorship_signals_dedup"),
        UniqueConstraint("id", "is_synthetic", name="uq_sponsorship_signals_id_synthetic"),
        CheckConstraint(_in_list("signal_type", SIGNAL_TYPES), name="ck_sponsorship_signals_type"),
        CheckConstraint(_in_list("signal_class", SIGNAL_CLASSES), name="ck_sponsorship_signals_class"),
        CheckConstraint(_in_list("identity_status", IDENTITY_STATUSES), name="ck_sponsorship_signals_identity"),
        CheckConstraint("(identity_status = 'resolved') = (brand_id IS NOT NULL)", name="ck_sponsorship_signals_brand_resolved"),
        CheckConstraint(_in_list("compensation_type", COMPENSATION_TYPES), name="ck_sponsorship_signals_compensation"),
        CheckConstraint("compensation_basis IS NULL OR " + _in_list("compensation_basis", COMPENSATION_BASES),
                        name="ck_sponsorship_signals_comp_basis"),
        CheckConstraint("compensation_type <> 'paid' OR compensation_basis IS NOT NULL", name="ck_sponsorship_signals_paid_basis"),
        CheckConstraint(_in_list("verification_status", SIGNAL_VERIFICATION), name="ck_sponsorship_signals_verification"),
        CheckConstraint("verification_status <> 'confirmed' OR (identity_status = 'resolved' "
                        "AND signal_class = 'sponsorship_signal')", name="ck_sponsorship_signals_confirmed"),
        CheckConstraint(_in_list("evidence_quality", EVIDENCE_QUALITIES), name="ck_sponsorship_signals_quality"),
        CheckConstraint(_in_list("lifecycle", SIGNAL_LIFECYCLES), name="ck_sponsorship_signals_lifecycle"),
        CheckConstraint(_in_list("freshness_basis", FRESHNESS_BASES), name="ck_sponsorship_signals_freshness_basis"),
        CheckConstraint("platform IS NULL OR " + _in_list("platform", PLATFORMS), name="ck_sponsorship_signals_platform"),
        CheckConstraint(_in_list("creator_eligibility", CREATOR_ELIGIBILITY), name="ck_sponsorship_signals_eligibility"),
        CheckConstraint("creator_eligibility <> 'eligible' OR (eligibility_policy_version IS NOT NULL AND NOT is_synthetic "
                        "AND signal_class = 'sponsorship_signal' AND identity_status = 'resolved')",
                        name="ck_sponsorship_signals_eligible_guard"),
        CheckConstraint("last_observed_at >= first_observed_at", name="ck_sponsorship_signals_seen_order"),
        CheckConstraint("summary IS NULL OR char_length(summary) <= 1000", name="ck_sponsorship_signals_summary"),
        CheckConstraint("availability IS NULL OR " + _in_list("availability", AVAILABILITIES),
                        name="ck_sponsorship_signals_availability"),
        CheckConstraint("validation_failures >= 0", name="ck_sponsorship_signals_validation_failures"),
        Index("ix_sponsorship_signals_revalidation", "next_validation_at",
              postgresql_where=text("next_validation_at IS NOT NULL")),
        Index("ix_sponsorship_signals_brand", "brand_id"),
        Index("ix_sponsorship_signals_subject", "subject_key"),
        Index("ix_sponsorship_signals_type_class", "signal_class", "signal_type"),
        Index("ix_sponsorship_signals_freshness", "freshness_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    signal_type: Mapped[str] = mapped_column(Text, nullable=False)
    signal_class: Mapped[str] = mapped_column(Text, nullable=False)
    brand_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="RESTRICT", name="fk_sponsorship_signals_brand"))
    identity_status: Mapped[str] = mapped_column(Text, nullable=False)
    identity_basis: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    candidate_brand_ids: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")  # ambiguous only
    subject_name: Mapped[str] = mapped_column(Text, nullable=False)  # the name as observed
    subject_domain: Mapped[str | None] = mapped_column(Text)
    subject_key: Mapped[str] = mapped_column(Text, nullable=False)
    topic_key: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    dedup_key: Mapped[str] = mapped_column(Text, nullable=False)
    platform: Mapped[str | None] = mapped_column(Text)
    compensation_type: Mapped[str] = mapped_column(Text, nullable=False, server_default="unknown")
    compensation_basis: Mapped[str | None] = mapped_column(Text)
    verification_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="unverified")
    evidence_quality: Mapped[str] = mapped_column(Text, nullable=False, server_default="weak")
    lifecycle: Mapped[str] = mapped_column(Text, nullable=False, server_default="observed")
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    effective_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    freshness_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    freshness_basis: Mapped[str] = mapped_column(Text, nullable=False, server_default="observed_only")
    requirements: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    summary: Mapped[str | None] = mapped_column(Text)
    reasons: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    # MS2 (recruitment): current availability, revalidation schedule and consecutive failed revalidations
    availability: Mapped[str | None] = mapped_column(Text)
    last_validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_validation_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    validation_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    creator_eligibility: Mapped[str] = mapped_column(Text, nullable=False, server_default="not_evaluated")
    eligibility_policy_version: Mapped[str | None] = mapped_column(Text)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(),
                                                 onupdate=func.now())


class SignalEvidence(Base):
    """Evidence supporting (or contradicting) a signal. Composite foreign keys carry is_synthetic from both sides,
    so a synthetic fixture can only ever link to synthetic rows and real signals only to real evidence."""

    __tablename__ = "signal_evidence"
    __table_args__ = (
        PrimaryKeyConstraint("signal_id", "evidence_id", name="pk_signal_evidence"),
        ForeignKeyConstraint(["signal_id", "is_synthetic"],
                             ["sponsorship_signals.id", "sponsorship_signals.is_synthetic"], ondelete="CASCADE",
                             name="fk_signal_evidence_signal"),
        ForeignKeyConstraint(["evidence_id", "is_synthetic"],
                             ["evidence_records.id", "evidence_records.is_synthetic"], ondelete="CASCADE",
                             name="fk_signal_evidence_evidence"),
        CheckConstraint(_in_list("role", EVIDENCE_ROLES), name="ck_signal_evidence_role"),
        CheckConstraint("quote IS NULL OR char_length(quote) <= 600", name="ck_signal_evidence_quote_length"),
        Index("ix_signal_evidence_evidence", "evidence_id"),
    )

    signal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    evidence_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    role: Mapped[str] = mapped_column(Text, nullable=False, server_default="supporting")
    quote: Mapped[str | None] = mapped_column(Text)  # verbatim excerpt of the evidence's observed_text
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ObservedCreator(Base):
    """An external creator seen in PUBLIC evidence. A research subject, deliberately separate from registered users
    (`users`, `creator_profiles`) and from private CRM data: no FK to either, no names, emails or contact data.
    Identified only through public platform handles (creator_platform_identities)."""

    __tablename__ = "observed_creators"
    __table_args__ = (UniqueConstraint("id", "is_synthetic", name="uq_observed_creators_id_synthetic"),)

    created_by_adapter: Mapped[str | None] = mapped_column(Text)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class CreatorPlatformIdentity(Base):
    __tablename__ = "creator_platform_identities"
    __table_args__ = (
        UniqueConstraint("platform", "handle", name="uq_creator_platform_identities_handle"),
        UniqueConstraint("platform", "platform_account_id", name="uq_creator_platform_identities_account"),
        ForeignKeyConstraint(["observed_creator_id", "is_synthetic"],
                             ["observed_creators.id", "observed_creators.is_synthetic"], ondelete="CASCADE",
                             name="fk_creator_platform_identities_creator"),
        CheckConstraint(_in_list("platform", PLATFORMS), name="ck_creator_platform_identities_platform"),
        CheckConstraint("handle ~ '^[a-z0-9._-]{1,60}$'", name="ck_creator_platform_identities_handle"),
        Index("ix_creator_platform_identities_creator", "observed_creator_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    observed_creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    platform: Mapped[str] = mapped_column(Text, nullable=False)
    handle: Mapped[str] = mapped_column(Text, nullable=False)  # lowercase public handle, no '@'
    platform_account_id: Mapped[str | None] = mapped_column(Text)
    profile_url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class BrandCreatorRelationship(Base):
    """An observed external collaboration between a RESOLVED brand and an observed creator (collaboration history is
    its evidence timeline). Unresolved brands cannot form relationships: they stay signals under investigation."""

    __tablename__ = "brand_creator_relationships"
    __table_args__ = (
        UniqueConstraint("brand_id", "observed_creator_id", "relationship_type", name="uq_brand_creator_relationships"),
        UniqueConstraint("id", "is_synthetic", name="uq_brand_creator_relationships_id_synthetic"),
        ForeignKeyConstraint(["observed_creator_id", "is_synthetic"],
                             ["observed_creators.id", "observed_creators.is_synthetic"], ondelete="CASCADE",
                             name="fk_brand_creator_relationships_creator"),
        CheckConstraint(_in_list("relationship_type", RELATIONSHIP_TYPES), name="ck_brand_creator_relationships_type"),
        CheckConstraint(_in_list("compensation_type", COMPENSATION_TYPES), name="ck_brand_creator_relationships_comp"),
        CheckConstraint("compensation_basis IS NULL OR " + _in_list("compensation_basis", COMPENSATION_BASES),
                        name="ck_brand_creator_relationships_comp_basis"),
        CheckConstraint("compensation_type <> 'paid' OR compensation_basis IS NOT NULL",
                        name="ck_brand_creator_relationships_paid_basis"),
        CheckConstraint(_in_list("verification_status", SIGNAL_VERIFICATION), name="ck_brand_creator_relationships_verif"),
        CheckConstraint("observation_count >= 1 AND last_observed_at >= first_observed_at",
                        name="ck_brand_creator_relationships_counters"),
        Index("ix_brand_creator_relationships_creator", "observed_creator_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("brands.id", ondelete="RESTRICT", name="fk_brand_creator_relationships_brand"),
        nullable=False)
    observed_creator_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    relationship_type: Mapped[str] = mapped_column(Text, nullable=False)
    compensation_type: Mapped[str] = mapped_column(Text, nullable=False, server_default="unknown")
    compensation_basis: Mapped[str | None] = mapped_column(Text)
    verification_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="unverified")
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observation_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class RelationshipEvidence(Base):
    __tablename__ = "relationship_evidence"
    __table_args__ = (
        PrimaryKeyConstraint("relationship_id", "evidence_id", name="pk_relationship_evidence"),
        ForeignKeyConstraint(["relationship_id", "is_synthetic"],
                             ["brand_creator_relationships.id", "brand_creator_relationships.is_synthetic"],
                             ondelete="CASCADE", name="fk_relationship_evidence_relationship"),
        ForeignKeyConstraint(["evidence_id", "is_synthetic"],
                             ["evidence_records.id", "evidence_records.is_synthetic"], ondelete="CASCADE",
                             name="fk_relationship_evidence_evidence"),
        Index("ix_relationship_evidence_evidence", "evidence_id"),
    )

    relationship_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    evidence_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ReverseAttribution(Base):
    """Public attributes attested in the verbatim quote of one relationship observation."""
    __tablename__ = "reverse_attributions"
    __table_args__ = (
        ForeignKeyConstraint(["relationship_id", "evidence_id"],
                             ["relationship_evidence.relationship_id", "relationship_evidence.evidence_id"],
                             ondelete="CASCADE", name="fk_reverse_relationship_evidence"),
        ForeignKeyConstraint(["signal_id", "evidence_id"], ["signal_evidence.signal_id", "signal_evidence.evidence_id"],
                             ondelete="CASCADE", name="fk_reverse_signal_evidence"),
        Index("ix_reverse_category", "category", "evidence_id"),
        Index("ix_reverse_evidence", "evidence_id"),
        CheckConstraint("revision > 0 AND (audience_size IS NULL OR audience_size >= 0)", name="ck_reverse_values"),
    )
    relationship_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    evidence_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    signal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    category: Mapped[str | None] = mapped_column(Text)
    niche_slug: Mapped[str | None] = mapped_column(Text)
    country: Mapped[str | None] = mapped_column(Text)
    audience_size: Mapped[int | None] = mapped_column(BigInteger)
    campaign: Mapped[str | None] = mapped_column(Text)


class AdapterState(Base):
    """Operational state of one source adapter: enabled flag (new adapters start disabled), checkpoint, quota window,
    failure back-off and a lease so only one runner executes an adapter at a time."""

    __tablename__ = "adapter_state"
    __table_args__ = (
        CheckConstraint("quota_used >= 0 AND consecutive_failures >= 0", name="ck_adapter_state_counters"),
    )

    adapter_key: Mapped[str] = mapped_column(Text, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    disabled_reason: Mapped[str | None] = mapped_column(Text)
    checkpoint: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    quota_window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    quota_used: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(),
                                                 onupdate=func.now())


class AdapterRun(Base):
    __tablename__ = "adapter_runs"
    __table_args__ = (
        CheckConstraint(_in_list("status", ADAPTER_RUN_STATUSES), name="ck_adapter_runs_status"),
        Index("ix_adapter_runs_adapter_started", "adapter_key", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    adapter_key: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    checkpoint_after: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)  # sanitized


class YouTubeQuota(Base):
    __tablename__ = "youtube_quota"
    __table_args__ = (
        CheckConstraint("pool IN ('search', 'read') AND used >= 0", name="ck_youtube_quota_values"),
    )

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    pool: Mapped[str] = mapped_column(Text, primary_key=True)
    used: Mapped[int] = mapped_column(Integer, nullable=False)


class YouTubeRemoval(Base):
    __tablename__ = "youtube_removals"

    channel_digest: Mapped[str] = mapped_column(Text, primary_key=True)


class MonitorPage(Base):
    """A scheduled, governed first-party URL and its two most recent normalized snapshots."""
    __tablename__ = "monitor_pages"
    __table_args__ = (
        UniqueConstraint("brand_id", "url_key", "is_synthetic", name="uq_monitor_page_url"),
        UniqueConstraint("id", "is_synthetic", name="uq_monitor_page_synthetic"),
        ForeignKeyConstraint(["evidence_id", "is_synthetic"], ["evidence_records.id", "evidence_records.is_synthetic"],
                             ondelete="CASCADE", name="fk_monitor_page_evidence"),
        CheckConstraint("kind IN ('home','sitemap','product','collection','campaign','partnership')", name="ck_monitor_kind"),
        CheckConstraint("status IN ('pending','active','failed','blocked','gone','alias')", name="ck_monitor_status"),
        CheckConstraint("failures >= 0 AND missing_count >= 0 AND (interval_minutes IS NULL OR interval_minutes >= 60)", name="ck_monitor_schedule"),
        Index("ix_monitor_due", "is_synthetic", "next_due_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    brand_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE"), nullable=False)
    domain: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    url_key: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), unique=True)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    previous_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    fingerprint: Mapped[str | None] = mapped_column(Text)
    etag: Mapped[str | None] = mapped_column(Text)
    last_modified: Mapped[str | None] = mapped_column(Text)
    final_url: Mapped[str | None] = mapped_column(Text)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    previous_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    interval_minutes: Mapped[int | None] = mapped_column(Integer)
    failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    missing_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int | None] = mapped_column(Integer)


class MonitorChange(Base):
    """Bounded history of observed changes, independent of sponsorship classification."""
    __tablename__ = "monitor_changes"
    __table_args__ = (
        ForeignKeyConstraint(["page_id", "is_synthetic"], ["monitor_pages.id", "monitor_pages.is_synthetic"],
                             ondelete="CASCADE", name="fk_monitor_change_page"),
        CheckConstraint("action IN ('added','modified','removed','page_removed')", name="ck_monitor_action"),
        Index("ix_monitor_change_page_date", "page_id", "observed_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    page_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    item_key: Mapped[str] = mapped_column(Text, nullable=False)
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    previous_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    signal_topic: Mapped[str | None] = mapped_column(Text)


class PartnershipObservation(Base):
    """MS6 source-specific program/case terms for an evidence revision and a shared MS1 claim."""
    __tablename__ = "partnership_observations"
    __table_args__ = (
        ForeignKeyConstraint(["signal_id", "evidence_id"], ["signal_evidence.signal_id", "signal_evidence.evidence_id"],
                             ondelete="CASCADE", name="fk_partnership_signal_evidence"),
        ForeignKeyConstraint(["relationship_id", "evidence_id"], ["relationship_evidence.relationship_id", "relationship_evidence.evidence_id"],
                             ondelete="CASCADE", name="fk_partnership_relationship_evidence"),
        CheckConstraint("revision >= 1", name="ck_partnership_revision"),
        CheckConstraint("publisher_kind IN ('brand','network','agency')", name="ck_partnership_publisher_kind"),
        CheckConstraint("kind IN ('program','case')", name="ck_partnership_kind"),
        CheckConstraint("compensation_model IN ('affiliate_commission','referral_reward','gifted','barter','fixed_fee','paid_unspecified','hybrid','unspecified')", name="ck_partnership_compensation"),
        CheckConstraint(_in_list("availability", AVAILABILITIES), name="ck_partnership_availability"),
        Index("ix_partnership_signal", "signal_id"),
        Index("ix_partnership_application", "application_url"),
    )
    evidence_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    signal_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    publisher_kind: Mapped[str] = mapped_column(Text, nullable=False)
    publisher_name: Mapped[str] = mapped_column(Text, nullable=False)
    program_type: Mapped[str] = mapped_column(Text, nullable=False)
    program_name: Mapped[str] = mapped_column(Text, nullable=False)
    brand_name: Mapped[str | None] = mapped_column(Text)
    application_url: Mapped[str | None] = mapped_column(Text)
    availability: Mapped[str] = mapped_column(Text, nullable=False)
    compensation_model: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False)
    relationship_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
