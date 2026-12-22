#!/bin/sh
# Readiness checks only. Never print environment values or customer data.
set -eu
cd "$(dirname "$0")/.."
sh scripts/preflight.sh
test -s bot/.env || { echo "Missing bot/.env"; exit 1; }
compose_seller() {
    if [ -f data/monitor/enabled ]; then
        docker compose -f docker-compose.yml -f monitoring/worker.example.yml "$@"
    else
        docker compose "$@"
    fi
}
compose_seller config -q
running=$(compose_seller ps --status running --services)
for unit in remnashop-db remnashop-redis remnashop remnashop-taskiq-worker; do
    echo "$running" | grep -Fxq "$unit" || { echo "Stopped $unit"; exit 1; }
    echo "Running $unit"
done
case "$(compose_seller exec -T remnashop-taskiq-worker printenv STARTERKIT_SCHEDULERS || true)" in
    0) if echo "$running" | grep -Fxq remnashop-taskiq-scheduler; then
           echo "Both embedded and standalone schedulers are enabled"; exit 1
       fi
       echo "Scheduler runs inside worker" ;;
    1|"") echo "$running" | grep -Fxq remnashop-taskiq-scheduler || {
              echo "Stopped remnashop-taskiq-scheduler"; exit 1;
          } ;;
    *) echo "Invalid STARTERKIT_SCHEDULERS"; exit 1 ;;
esac
compose_seller exec -T remnashop sh -c '
    if [ "${DOBBY_ACCESS_MODE:-sales}" = sales ]; then
        d=${BOT_THEME_DIR:-assets/brand}
        python -I src/core/public_docs.py "$d" "$d"
    fi'
compose_seller exec -T remnashop python - < scripts/readiness.py
