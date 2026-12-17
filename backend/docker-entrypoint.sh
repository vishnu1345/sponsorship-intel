#!/bin/sh
# Apply database migrations before starting the API (disable with RUN_MIGRATIONS=false).
set -eu
if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
  echo "Running database migrations (alembic upgrade head)..."
  alembic upgrade head
fi
exec "$@"
