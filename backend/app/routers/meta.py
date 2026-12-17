"""Public, non-tenant reference data used by the frontend."""

from fastapi import APIRouter

from app.legal import CURRENT_TERMS_VERSION, PRIVACY_PATH, TERMS_ARE_PLACEHOLDER, TERMS_PATH
from app.schemas import CategoryOut, LegalInfoOut
from app.taxonomy import CATEGORIES

router = APIRouter(tags=["reference"])


@router.get("/taxonomy/categories", response_model=list[CategoryOut])
def list_categories() -> list[CategoryOut]:
    return [CategoryOut(id=c.id, label=c.label) for c in CATEGORIES]


@router.get("/legal/current", response_model=LegalInfoOut)
def current_legal() -> LegalInfoOut:
    return LegalInfoOut(
        terms_version=CURRENT_TERMS_VERSION,
        placeholder=TERMS_ARE_PLACEHOLDER,
        terms_path=TERMS_PATH,
        privacy_path=PRIVACY_PATH,
    )
