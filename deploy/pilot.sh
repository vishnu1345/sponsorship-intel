#!/usr/bin/env bash
# Private pilot operations on the VM (run from the repository root). Prints no secrets.
#
#   deploy/pilot.sh up                 build images and start/refresh every service (migrations run on start)
#   deploy/pilot.sh init               first run only: seed the registry (idempotent)
#   deploy/pilot.sh status             containers, health and provider probes
#   deploy/pilot.sh logs [service]     last 200 log lines (all services, or one)
#   deploy/pilot.sh report [hours]     pilot report (24/48/72) + CPU, memory and disk use
#   deploy/pilot.sh test-email ADDR    one test message to an address in PILOT_ALLOWED_EMAILS
#   deploy/pilot.sh email-off|email-on switch real email off (console: nothing sent) or back on
#   deploy/pilot.sh restart [service]  restart everything, or one service
#   deploy/pilot.sh stop               stop all containers (data kept; `up` resumes)
#   deploy/pilot.sh down               remove containers and network (data volumes kept)
#   deploy/pilot.sh destroy-data       remove containers AND all pilot data (asks for confirmation)
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f deploy/.env.pilot ] || { echo "deploy/.env.pilot is missing (create it with deploy/make_pilot_env.py)" >&2; exit 1; }
OVERRIDES=deploy/.env.pilot-overrides   # operator switches (email-off); git-ignored like every .env.*
touch "$OVERRIDES" && chmod 600 "$OVERRIDES"

dc() {
  docker compose -p sponsorship-pilot -f docker-compose.yml -f docker-compose.pilot.yml \
    --env-file deploy/.env.pilot --env-file config/cloud-intelligence.env --env-file config/pilot.env \
    --env-file "$OVERRIDES" "$@"
}

cmd="${1:-status}"; shift || true
case "$cmd" in
  up)
    dc build
    dc up -d --remove-orphans
    dc ps --format '{{.Service}}\t{{.Status}}'
    ;;
  init)
    dc exec -T backend python -m app.seed
    ;;
  status)
    dc ps --format '{{.Service}}\t{{.Status}}'
    dc logs --no-log-prefix --since 24h article-processor research-worker digest-worker 2>/dev/null \
      | grep -E 'event=(provider\.status|digest\.provider)' | tail -8 || true
    ;;
  logs)
    dc logs --tail 200 "$@"
    ;;
  report)
    dc exec -T backend python -m app.pilot_report --hours "${1:-24}"
    echo; echo "hosting consumption:"
    docker stats --no-stream --format '  {{.Name}}: cpu {{.CPUPerc}}, mem {{.MemUsage}}' | sed 's/sponsorship-pilot-//'
    df -h / | awk 'NR==2 {print "  disk /: " $3 " used of " $2 " (" $5 ")"}'
    free -m | awk '/Mem:/ {print "  memory: " $3 " MiB used of " $2 " MiB"}'
    uptime | sed 's/^/  /'
    ;;
  test-email)
    [ -n "${1:-}" ] || { echo "usage: deploy/pilot.sh test-email ADDRESS" >&2; exit 1; }
    dc exec -T digest-worker python -m app.workers.digest_worker --test-email "$1"
    ;;
  email-off)
    grep -v '^EMAIL_PROVIDER=' "$OVERRIDES" > "$OVERRIDES.tmp" || true
    echo 'EMAIL_PROVIDER=console' >> "$OVERRIDES.tmp" && mv "$OVERRIDES.tmp" "$OVERRIDES" && chmod 600 "$OVERRIDES"
    dc up -d digest-worker && echo "real email OFF (console provider: nothing leaves the VM)"
    ;;
  email-on)
    grep -v '^EMAIL_PROVIDER=' "$OVERRIDES" > "$OVERRIDES.tmp" || true
    mv "$OVERRIDES.tmp" "$OVERRIDES" && chmod 600 "$OVERRIDES"
    dc up -d digest-worker && echo "real email ON (config/pilot.env: Brevo SMTP, approved recipients only)"
    ;;
  restart)
    dc restart "$@"
    ;;
  stop)
    dc stop
    ;;
  down)
    dc down
    ;;
  destroy-data)
    read -r -p "Delete ALL pilot data (database, model cache, certificates)? Type DELETE: " answer
    [ "$answer" = "DELETE" ] && dc down -v || echo "cancelled"
    ;;
  *)
    sed -n '2,15p' "$0"; exit 1
    ;;
esac
