# syntax=docker/dockerfile:1

# ---- base: runtime dependencies only ----------------------------------------
FROM python:3.12-slim-trixie AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system app && useradd --system --gid app --home-dir /app app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alembic.ini docker-entrypoint.sh ./
COPY alembic ./alembic
COPY app ./app

EXPOSE 8000
ENTRYPOINT ["./docker-entrypoint.sh"]

# ---- dev: adds test tooling; used by docker-compose -------------------------
FROM base AS dev
COPY requirements-dev.txt pytest.ini ./
RUN pip install -r requirements-dev.txt
COPY tests ./tests
# Let the non-root user write pytest's cache in the working directory.
RUN chown app:app /app
USER app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]

# ---- processor: dev + local ML models for the article processing worker -----
# CPU-only PyTorch from the official CPU wheel index (no CUDA libraries, ~1/5 the size),
# installed first so sentence-transformers does not pull a CUDA build from PyPI.
FROM dev AS processor
USER root
COPY requirements-processing.txt ./
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch==2.15.0 \
 && pip install -r requirements-processing.txt
# Hugging Face cache (model weights) lives on a named volume mounted here; created owned by
# `app` so a fresh volume inherits the ownership. Weights are downloaded once, on first start.
RUN mkdir -p /models/huggingface && chown -R app:app /models
ENV HF_HOME=/models/huggingface \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false
USER app
CMD ["python", "-m", "app.workers.article_processor"]

# ---- runtime: minimal image without test tooling ----------------------------
FROM base AS runtime
USER app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
