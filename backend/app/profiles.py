"""Creator profile helpers shared by routers."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CreatorProfile, User
from app.schemas import ProfileOut, UserOut


def get_profile(db: Session, user_id: uuid.UUID) -> CreatorProfile | None:
    return db.scalars(select(CreatorProfile).where(CreatorProfile.user_id == user_id)).one_or_none()


def is_onboarding_completed(db: Session, user_id: uuid.UUID) -> bool:
    completed_at = db.scalar(
        select(CreatorProfile.onboarding_completed_at).where(CreatorProfile.user_id == user_id)
    )
    return completed_at is not None


def user_out(db: Session, user: User) -> UserOut:
    return UserOut(id=user.id, email=user.email, onboarding_completed=is_onboarding_completed(db, user.id),
                   is_admin=user.is_admin)


def profile_out(profile: CreatorProfile, user: User) -> ProfileOut:
    return ProfileOut(
        display_name=profile.display_name,
        categories=list(profile.categories),
        audience_size=profile.audience_size,
        ig_handle=profile.ig_handle,
        onboarding_completed_at=profile.onboarding_completed_at,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
        terms_version=user.terms_version,
        terms_accepted_at=user.terms_accepted_at,
    )
