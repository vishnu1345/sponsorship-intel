"""FastAPI application entry point for the sponsorship-intel backend."""

import logging

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.routers import (
    admin, auth, brands, contacts, dashboard, discovery, feedback, leads, meta, niches, notes, notifications, pitches, search, sources, users,
)

logger = logging.getLogger("app")

# Fail fast at startup if required settings (e.g. JWT_SECRET) are missing or unsafe.
get_settings()

app = FastAPI(title="sponsorship-intel API", version="0.4.0")
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(notes.router)
app.include_router(meta.router)
app.include_router(brands.router)
app.include_router(sources.router)
app.include_router(discovery.router)
app.include_router(search.router)
app.include_router(leads.router)
app.include_router(contacts.router)
app.include_router(niches.router)
app.include_router(notifications.router)
app.include_router(pitches.router)
app.include_router(feedback.router)
app.include_router(dashboard.router)
app.include_router(admin.router)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Pydantic errors echo the rejected value ("input"); drop it so passwords are never
    # reflected in responses.
    errors = [
        {k: v for k, v in err.items() if k in {"type", "loc", "msg"}} for err in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": jsonable_encoder(errors)},
    )


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # Log the exception type and route only; never return internals to the client.
    logger.error("Unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "Internal server error"},
    )


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness probe used by Docker Compose, CI and the frontend proxy."""
    return {"status": "ok"}
