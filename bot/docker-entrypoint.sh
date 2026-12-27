#!/bin/sh
set -e
case "${DOBBY_ACCESS_MODE-sales}:${DOBBY_OWNER_ONLY-0}:${DOBBY_ACCESS_REQUESTS-0}" in
    sales:0:0) ;;
    *) echo "Unsupported access policy. Keep manual deployments on snapshot/manual-access." >&2; exit 1 ;;
esac

ASSETS_CONTAINER_PATH="/opt/remnashop/assets"
ASSETS_DEFAULT_PATH="/opt/remnashop/assets.default"

UVICORN_RELOAD_ARGS=""

echo "Starting asset initialization"

# Default cards are generated in memory. Keep existing operator files in place.
mkdir -p "${ASSETS_CONTAINER_PATH}/banners"

# --- Migrate legacy layout: move pre-0.8 *.ftl (except custom.ftl) into .legacy/ ---
# Built-in translations now ship in assets.default; the user volume keeps only custom.ftl.
# Skipped when assets.default is absent (local dev bind-mounts src into assets directly).
USER_TRANSLATIONS="${ASSETS_CONTAINER_PATH}/translations"
if [ -d "$ASSETS_DEFAULT_PATH" ] && [ -d "$USER_TRANSLATIONS" ]; then
    for locale_dir in "$USER_TRANSLATIONS"/*/; do
        [ -d "$locale_dir" ] || continue
        for ftl in "$locale_dir"*.ftl; do
            [ -f "$ftl" ] || continue
            case "$(basename "$ftl")" in
                custom.ftl) continue ;;
            esac
            mkdir -p "${locale_dir}.legacy"
            mv "$ftl" "${locale_dir}.legacy/"
            echo "Moved legacy translation $(basename "$ftl") -> ${locale_dir}.legacy/"
        done
    done
fi

# --- Bootstrap custom.ftl for each locale in assets.default ---
if [ -d "${ASSETS_DEFAULT_PATH}/translations" ]; then
    for locale_dir in "${ASSETS_DEFAULT_PATH}/translations"/*/; do
        locale=$(basename "$locale_dir")
        USER_LOCALE_DIR="${ASSETS_CONTAINER_PATH}/translations/${locale}"
        CUSTOM_FTL="${USER_LOCALE_DIR}/custom.ftl"
        TEMPLATE_FTL="${ASSETS_DEFAULT_PATH}/translations/${locale}/custom.ftl"
        mkdir -p "$USER_LOCALE_DIR"
        if [ ! -f "$CUSTOM_FTL" ]; then
            # Copy the template custom.ftl from defaults (contains usage comments, no overrides)
            if [ -f "$TEMPLATE_FTL" ]; then
                cp "$TEMPLATE_FTL" "$CUSTOM_FTL"
                echo "Created custom.ftl for locale: ${locale}"
            else
                touch "$CUSTOM_FTL"
                echo "Created empty custom.ftl for locale: ${locale}"
            fi
        elif [ -f "$TEMPLATE_FTL" ]; then
            # User's custom.ftl is left untouched; refresh the reference template for diffing
            cp "$TEMPLATE_FTL" "${CUSTOM_FTL}.example"
        fi
    done
fi

echo "Asset initialization complete"


echo "Migrating database"

if [ -n "${DATABASE_SQLITE_PATH:-}" ]; then
    python -m src.infrastructure.database.sqlite_check
elif ! alembic -c src/infrastructure/database/alembic.ini upgrade head; then
    echo "Database migration failed! Exiting container..."
    exit 1
fi

echo "Migrations deployed successfully"


if [ "$UVICORN_RELOAD_ENABLED" = "true" ]; then
    echo "Uvicorn will run with reload enabled"
    UVICORN_RELOAD_ARGS="--reload --reload-dir /opt/remnashop/src --reload-dir /opt/remnashop/assets --reload-include *.ftl"
else
    echo "Uvicorn will run without reload"
fi

exec uvicorn src.__main__:application --host "${APP_HOST:-0.0.0.0}" --port "${APP_PORT:-5000}" --factory --use-colors ${UVICORN_RELOAD_ARGS}