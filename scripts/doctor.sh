#!/bin/sh
# Readiness checks only. Never print environment values or customer data.
set -eu
cd "$(dirname "$0")/.."
sh scripts/preflight.sh
test -s bot/.env || { echo "Missing bot/.env"; exit 1; }
db_unit=remnashop-db
if grep -q '^DATABASE_SQLITE_PATH=.' bot/.env; then db_unit=""; fi
compose_seller() {
    if [ -z "$db_unit" ]; then
        if [ -f data/monitor/enabled ]; then
            docker compose -f docker-compose.yml -f docker-compose.sqlite.yml -f monitoring/sqlite.example.yml "$@"
        else
            docker compose -f docker-compose.yml -f docker-compose.sqlite.yml "$@"
        fi
        return
    fi
    if [ -f data/monitor/enabled ]; then
        docker compose -f docker-compose.yml -f monitoring/worker.example.yml "$@"
    else
        docker compose "$@"
    fi
}
compose_seller config -q
running=$(compose_seller ps --status running --services)
units=remnashop
if [ -n "$db_unit" ]; then
    units="$units $db_unit remnashop-redis remnashop-taskiq-worker"
fi
for unit in $units; do
    echo "$running" | grep -Fxq "$unit" || { echo "Stopped $unit"; exit 1; }
    echo "Running $unit"
done
if [ -n "$db_unit" ]; then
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
else
    echo "SQLite queue and scheduler run inside the bot"
fi
compose_seller exec -T remnashop sh -c '
    if [ "${DOBBY_ACCESS_MODE:-sales}" = sales ]; then
        d=${BOT_THEME_DIR:-assets/brand}
        python -I src/core/public_docs.py "$d" "$d"
    fi'
compose_seller exec -T remnashop python - < scripts/readiness.py
