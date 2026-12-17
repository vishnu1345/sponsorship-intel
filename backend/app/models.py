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
    DateTime,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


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
