"""Shared helpers for registry routers: error translation and pagination params."""

from typing import Annotated, NoReturn

from fastapi import HTTPException, Query, status

from app.registry_schemas import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE
from app.registry_service import RegistryConflict, RegistryValidationError

PageParam = Annotated[int, Query(ge=1, le=10_000, description="1-based page number")]
PageSizeParam = Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE, description=f"Items per page (max {MAX_PAGE_SIZE})")]
DEFAULT_PAGE = 1
DEFAULT_SIZE = DEFAULT_PAGE_SIZE


def raise_validation(err: RegistryValidationError) -> NoReturn:
    raise HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=[{"type": "value_error", "loc": ["body", err.field], "msg": err.message}],
    )


def raise_conflict(err: RegistryConflict) -> NoReturn:
    raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{err.message} (existing id: {err.existing_id})")
