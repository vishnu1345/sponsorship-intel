"""FastAPI application entry point for the sponsorship-intel backend."""

from fastapi import FastAPI

app = FastAPI(title="sponsorship-intel API", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness probe used by Docker Compose, CI and the frontend proxy."""
    return {"status": "ok"}
