"""SYNTHETIC fixtures for the browser research-workflow e2e (Playwright `e2e/research.spec.ts`).

Runs ONLY against a database whose name ends in `_test` (the Compose `e2e` profile uses `<POSTGRES_DB>_e2e_test`).
Everything created here is invented: brands on *.example.com, articles on fixtures.example.com, contacts marked
"SYNTHETIC". It is never written to the real intelligence database.

    python -m tests.e2e_fixtures create-db   # create the database if missing (before migrations)
    python -m tests.e2e_fixtures load        # reset + load the synthetic world + run matching once
    python -m tests.e2e_fixtures rematch     # rerun matching (must not change CRM data)

Test-only credentials come from the environment: E2E_PASSWORD (required for `load`), E2E_CREATOR_A_EMAIL,
E2E_CREATOR_B_EMAIL, E2E_ADMIN_EMAIL (defaults below; the admin is a SYNTHETIC administrator for the admin smoke spec).
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import create_engine, text

from app.db import get_engine, get_sessionmaker, normalize_database_url

DEFAULT_A = "e2e-research-a@example.com"
DEFAULT_B = "e2e-research-b@example.com"
DEFAULT_ADMIN = "e2e-admin@example.com"


def _db_url() -> str:
    url = normalize_database_url(os.environ["DATABASE_URL"])
    name = urlsplit(url).path.lstrip("/")
    if not name.endswith("_test"):
        sys.exit(f"Refusing: e2e fixtures only run against a *_test database (got {name!r})")
    return url


def create_db() -> None:
    url = _db_url()
    name = urlsplit(url).path.lstrip("/")
    engine = create_engine(urlsplit(url)._replace(path="/postgres").geturl(), isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        if not conn.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}):
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine.dispose()


def _user(email: str, password: str, categories: list[str], keywords: list[str], niches: list[str]) -> None:
    from app.legal import CURRENT_TERMS_VERSION
    from app.models import CreatorNiche, CreatorProfile, Niche, User
    from app.security import hash_password

    now = datetime.now(UTC)
    with get_sessionmaker()() as s:
        u = User(email=email, hashed_password=hash_password(password), is_active=True, terms_accepted_at=now,
                 terms_version=CURRENT_TERMS_VERSION, is_synthetic=True)  # Phase 15D marker
        s.add(u)
        s.flush()
        handle = email.split("@")[0].replace("-", "_")[:30]
        p = CreatorProfile(user_id=u.id, display_name=f"SYNTHETIC {handle}", categories=categories, audience_size=12000,
                           ig_handle=handle, onboarding_completed_at=now, keywords=keywords)
        s.add(p)
        s.flush()
        for slug in niches:
            s.add(CreatorNiche(creator_profile_id=p.id, niche_id=s.query(Niche.id).filter(Niche.slug == slug).scalar()))
        s.commit()


def _admin(email: str, password: str) -> None:
    """A SYNTHETIC administrator; the web app requires a creator profile for every signed-in user."""
    from app.models import User

    _user(email, password, ["lifestyle"], [], [])
    with get_sessionmaker()() as s:
        s.query(User).filter(User.email == email).update({User.is_admin: True})
        s.commit()


def load() -> None:
    _db_url()
    password = os.environ.get("E2E_PASSWORD", "")
    if len(password) < 15:
        sys.exit("Set E2E_PASSWORD (>= 15 characters, test-only) to load the e2e fixtures")
    from app.contacts.service import ContactInput, create_contact
    from tests.db_reset import reset_database
    from tests.matching_helpers import add_event, article, matcher, seed_niches
    from tests.processing_helpers import HashingEmbeddingProvider
    from tests.search_helpers import add_registry_brand, embed_registry

    reset_database(get_engine())
    seed_niches()  # registry seed (real brands/niches) gives the taxonomy; leads below use synthetic brands only
    now = datetime.now(UTC)
    ago = lambda d: now - timedelta(days=d)  # noqa: E731
    glow = add_registry_brand("Glowleaf Organics", description="SYNTHETIC organic skincare brand: serums, sunscreen.",
                              industries=["beauty_personal_care"], business_models=["d2c"], niches=["organic-skincare"])
    lumina = add_registry_brand("Lumina Haircare", description="SYNTHETIC haircare brand: shampoos and hair oils.",
                                industries=["beauty_personal_care"], niches=["haircare"])
    voltix = add_registry_brand("Voltix Audio", description="SYNTHETIC wireless earbuds and speakers.",
                                industries=["consumer_electronics"], niches=["audio-wearables"])
    embed_registry(HashingEmbeddingProvider(max_input_tokens=256))

    def ev(brand, title, summary, days, signal, **kw):
        a = article(title, summary, ago(days), url=f"https://fixtures.example.com/e2e/{abs(hash(title))}")
        return add_event(brand, title, signal=signal, articles=[a], description=summary, **kw)

    ev(glow, "Glowleaf Organics invites skincare creators for serum campaign",
       "SYNTHETIC: the organic skincare brand calls for beauty creators to apply.", 2,
       "public_creator_recruitment", confirmed=True, expires_at=now + timedelta(days=20), event_date=ago(1))
    ev(glow, "Glowleaf Organics launches vitamin C sunscreen", "SYNTHETIC: new organic skincare sunscreen range.", 4,
       "product_launch")
    ev(lumina, "Lumina Haircare festive haircare offers", "SYNTHETIC: discounts on hair oils.", 3, "seasonal_promotion")
    ev(voltix, "Voltix Audio influencer campaign for new earbuds", "SYNTHETIC: tech creators to review earbuds.", 2,
       "influencer_campaign", confirmed=True)

    with get_sessionmaker()() as s:
        src = "https://glowleaforganics.example.com/collaborate"
        create_contact(s, glow, ContactInput(
            "email", "creators@glowleaforganics.example.com", "influencer_partnerships",
            description="SYNTHETIC test contact (not a real address).", source_url=src,
            source_kind="official_partnership_page", verification_status="source_verified"), discovery_method="manual")
        create_contact(s, glow, ContactInput(
            "partnership_page", src, "unknown", description="SYNTHETIC test page.", source_url=src,
            source_kind="official_partnership_page", verification_status="source_verified"), discovery_method="manual")
        create_contact(s, glow, ContactInput(
            "email", "help@glowleaforganics.example.com", "customer_support",
            description="SYNTHETIC test contact.", source_url="https://glowleaforganics.example.com/help",
            source_kind="official_website", verification_status="source_verified",
            last_verified_at=now - timedelta(days=120)), discovery_method="manual")  # stale
        s.commit()  # Lumina and Voltix have no contacts: exercises the empty state

    _user(os.environ.get("E2E_CREATOR_A_EMAIL", DEFAULT_A), password, ["beauty"], ["sunscreen", "serum"], ["skincare"])
    _user(os.environ.get("E2E_CREATOR_B_EMAIL", DEFAULT_B), password, ["technology"], ["earbuds"], [])
    _admin(os.environ.get("E2E_ADMIN_EMAIL", DEFAULT_ADMIN), password)
    rematch()
    with get_sessionmaker()() as s:
        n = s.scalar(text("SELECT count(*) FROM leads"))
    print(f"SYNTHETIC e2e fixtures loaded: {n} leads")


def rematch() -> None:
    _db_url()
    from tests.matching_helpers import matcher
    run = matcher().run(now=datetime.now(UTC))
    print(f"matching run {run.status}: created={run.leads_created} updated={run.leads_updated} "
          f"failures={run.failures}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"create-db": create_db, "load": load, "rematch": rematch}.get(cmd, lambda: sys.exit(__doc__))()
