"""Current user, and the creator profile used for onboarding."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.deps import AuthContext, CurrentUser, DbSession, require_csrf
from app.legal import CURRENT_TERMS_VERSION
from app.matching.requests import current_fingerprint, request_match
from app.models import CreatorProfile, User
from app.profiles import get_profile, profile_out, user_out
from app.schemas import ProfileOut, ProfileUpsert, UserOut

router = APIRouter(prefix="/users", tags=["users"])

PROFILE_NOT_FOUND = "Creator profile not found"


@router.get("/me", response_model=UserOut)
def read_me(user: CurrentUser, db: DbSession) -> UserOut:
    return user_out(db, user)


@router.get(
    "/profile",
    response_model=ProfileOut,
    responses={404: {"description": "Onboarding has not started: `{\"detail\": \"Creator profile not found\"}`"}},
)
def read_profile(user: CurrentUser, db: DbSession) -> ProfileOut:
    profile = get_profile(db, user.id)  # scoped to the authenticated user only
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=PROFILE_NOT_FOUND)
    return profile_out(profile, user)


@router.post(
    "/profile",
    response_model=ProfileOut,
    responses={
        201: {"description": "Profile created and onboarding completed"},
        400: {"description": "Terms not accepted (initial onboarding) or unsupported terms version"},
    },
)
def upsert_profile(
    body: ProfileUpsert,
    response: Response,
    ctx: Annotated[AuthContext, Depends(require_csrf)],
    db: DbSession,
) -> ProfileOut:
    """Create (201) or update (200) the caller's profile in one transaction.

    The user row is locked (SELECT ... FOR UPDATE) so concurrent or repeated submissions
    are serialized; UNIQUE(user_id) is the database backstop against duplicates.
    """
    user = db.scalars(select(User).where(User.id == ctx.user.id).with_for_update()).one()
    profile = get_profile(db, user.id)
    creating = profile is None
    now = datetime.now(UTC)  # server-assigned; client timestamps are never accepted

    if creating and body.accept_terms is not True:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="You must accept the terms and privacy notice to complete onboarding",
        )
    if body.accept_terms is True:
        if body.terms_version != CURRENT_TERMS_VERSION:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="Unsupported or outdated terms version; reload the page and try again",
            )
        user.terms_accepted_at = now
        user.terms_version = CURRENT_TERMS_VERSION
    # On updates, omitted/false accept_terms leaves the recorded acceptance unchanged.

    before = None if creating else current_fingerprint(db, profile.id)
    was_onboarded = profile is not None and profile.onboarding_completed_at is not None
    if creating:
        profile = CreatorProfile(user_id=user.id)  # owner from the verified token only
        db.add(profile)
    assert profile is not None
    profile.display_name = body.display_name
    profile.categories = body.categories
    profile.audience_size = body.audience_size
    profile.ig_handle = body.ig_handle
    if profile.onboarding_completed_at is None and user.terms_accepted_at is not None:
        profile.onboarding_completed_at = now  # set once; preserved on later edits
    if profile.onboarding_completed_at is not None:
        # Phase 15D: queue asynchronous matching for this creator in the same transaction (never inference here)
        db.flush()
        after = current_fingerprint(db, profile.id)
        if not was_onboarded or after != before:
            request_match(db, profile.id, "profile" if was_onboarded else "onboarding", after)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Profile was modified concurrently; retry") from None
    db.refresh(profile)
    db.refresh(user)
    response.status_code = status.HTTP_201_CREATED if creating else status.HTTP_200_OK
    return profile_out(profile, user)
