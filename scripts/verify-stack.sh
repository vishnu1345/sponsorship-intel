#!/usr/bin/env bash
# Bounded readiness + smoke checks for the Docker Compose stack.
# Usage: scripts/verify-stack.sh            (stack must already be `up -d`)
# Env:   TIMEOUT_SECONDS (default 180), BACKEND_HOST_PORT, FRONTEND_HOST_PORT
set -euo pipefail

cd "$(dirname "$0")/.."
if [[ -f .env ]]; then set -a; source .env; set +a; fi

TIMEOUT_SECONDS="${TIMEOUT_SECONDS:-180}"
BACKEND="http://127.0.0.1:${BACKEND_HOST_PORT:-8000}"
FRONTEND="http://127.0.0.1:${FRONTEND_HOST_PORT:-3000}"

fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { echo "PASS: $*"; }

wait_healthy() {
  local service="$1" deadline=$((SECONDS + TIMEOUT_SECONDS)) cid state
  cid="$(docker compose ps -q "$service")"
  [[ -n "$cid" ]] || fail "service '$service' has no container"
  echo "Waiting up to ${TIMEOUT_SECONDS}s for '$service' to be healthy..."
  while (( SECONDS < deadline )); do
    state="$(docker inspect -f '{{.State.Health.Status}}' "$cid" 2>/dev/null || echo unknown)"
    [[ "$state" == "healthy" ]] && { pass "$service is healthy"; return 0; }
    [[ "$(docker inspect -f '{{.State.Running}}' "$cid")" == "true" ]] || fail "$service exited"
    sleep 3
  done
  fail "$service not healthy after ${TIMEOUT_SECONDS}s (last state: $state)"
}

# Assert URL returns HTTP 200 and JSON body {"status": "ok"}.
check_health_json() {
  local label="$1" url="$2" body code
  body="$(curl -sS --max-time 10 -w '\n%{http_code}' "$url")" || fail "$label: request to $url failed"
  code="${body##*$'\n'}"; body="${body%$'\n'*}"
  [[ "$code" == "200" ]] || fail "$label: expected HTTP 200, got $code (body: $body)"
  python3 -c 'import json,sys; b=json.loads(sys.argv[1]); sys.exit(0 if b.get("status")=="ok" else 1)' "$body" \
    || fail "$label: expected status ok, got: $body"
  pass "$label -> HTTP $code $body"
}

wait_healthy postgres
wait_healthy backend
wait_healthy frontend

psql_q() { docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "$1"; }

[[ "$(psql_q 'SELECT 1')" == "1" ]] || fail "PostgreSQL did not answer SELECT 1"
pass "PostgreSQL accepts connections ($(psql_q 'SHOW server_version'))"

vector_version="$(psql_q "SELECT extversion FROM pg_extension WHERE extname = 'vector'")"
[[ -n "$vector_version" ]] || fail "pgvector extension is not enabled"
[[ "$(psql_q "SELECT '[1,2,3]'::vector <-> '[1,2,4]'::vector")" == "1" ]] || fail "vector distance query failed"
pass "pgvector extension enabled (version $vector_version) and vector query works"

check_health_json "backend /health" "$BACKEND/health"
check_health_json "frontend proxy /api/health" "$FRONTEND/api/health"

code="$(curl -sS --max-time 30 -o /dev/null -w '%{http_code}' "$FRONTEND/")"
[[ "$code" == "200" ]] || fail "frontend page returned HTTP $code"
pass "frontend page / -> HTTP $code"

echo "All stack checks passed."
