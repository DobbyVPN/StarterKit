#!/bin/sh
# StarterKit: install and start the bot with one command.
#
#   sh install.sh
#
# Asks for what only you know (bot token, your Telegram ID, YooKassa shop, the VPN server
# access the team gave you), generates the rest (encryption key, database password, the bot's
# SSH key for the VPN server), writes bot/.env and starts the bot in Docker.
#
# Answers can also come from the environment, for unattended installs: INSTALL_BOT_TOKEN,
# INSTALL_OWNER_ID, INSTALL_SUPPORT_USERNAME, INSTALL_YOOKASSA_SHOP_ID,
# INSTALL_YOOKASSA_SECRET_KEY, INSTALL_SFTP_HOST, INSTALL_SFTP_PORT, INSTALL_SFTP_USER,
# INSTALL_SFTP_HOST_KEY, INSTALL_SUBSCRIPTION_URL. INSTALL_NO_START=1 writes the files without starting Docker.
set -eu

cd "$(dirname "$0")"
ENV_FILE=bot/.env
DATA_DIR=data/bot

say() { printf '%s\n' "$*"; }
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

need() { command -v "$1" >/dev/null 2>&1 || fail "$1 is not installed. $2"; }

# ask VAR "Question" [default] [secret]
ask() {
    var=$1 question=$2 default=${3-} secret=${4-}
    eval "preset=\${INSTALL_$var-}"
    if [ -n "$preset" ]; then
        eval "$var=\$preset"
        return
    fi
    if [ -n "$default" ] && [ -z "${4-}" ]; then question="$question [$default]"; fi
    printf '%s: ' "$question"
    if [ -n "$secret" ] && [ -t 0 ]; then
        stty -echo
        read -r answer || answer=""
        stty echo
        printf '\n'
    else
        read -r answer || answer=""
    fi
    eval "$var=\${answer:-\$default}"
}

# set_env KEY VALUE: replace "KEY=..." in .env, or add it at the end.
set_env() {
    KEY=$1 VALUE=$2 awk '
        BEGIN { key = ENVIRON["KEY"]; line = key "=" ENVIRON["VALUE"]; done = 0 }
        index($0, key "=") == 1 { print line; done = 1; next }
        { print }
        END { if (!done) print line }
    ' "$ENV_FILE" > "$ENV_FILE.tmp"
    mv "$ENV_FILE.tmp" "$ENV_FILE"
}

current() { awk -F= -v k="$1" 'index($0, k "=") == 1 { sub(/^[^=]*=/, ""); print; exit }' "$ENV_FILE"; }
# previous KEY: its value in an existing bot/.env, so a rerun does not ask to retype it.
previous() { if [ -f "$ENV_FILE" ]; then current "$1"; fi; }

random_b64() { openssl rand -base64 32 | tr -d '\n'; }
random_hex() { openssl rand -hex "$1"; }

need openssl "Install it with your package manager (e.g. apt install openssl)."
need ssh-keygen "Install OpenSSH (e.g. apt install openssh-client)."
if [ "${INSTALL_NO_START-}" != 1 ]; then
    if [ -f "$ENV_FILE" ]; then
        sh scripts/preflight.sh
    else
        sh scripts/preflight.sh fresh
    fi
fi

if [ -f "$ENV_FILE" ] && [ -z "${INSTALL_BOT_TOKEN-}" ]; then
    ask REPLACE "bot/.env exists already. Write it again? Keys and passwords are kept (y/N)"
    case "$REPLACE" in y|Y|yes) ;; *) say "Nothing changed."; exit 0 ;; esac
fi

say "StarterKit setup. Press Enter to accept a [default]."
say ""
say "1. The bot (create it in @BotFather)"
ask BOT_TOKEN "Bot token (blank keeps current)" "$(previous BOT_TOKEN)" secret
printf '%s' "$BOT_TOKEN" | grep -Eq '^[0-9]+:[A-Za-z0-9_-]{30,}$' || fail "this does not look like a bot token."
BRAND_NAME=$(previous BOT_BRAND_NAME)
if [ -z "${INSTALL_BOT_TOKEN-}" ] || [ -n "${INSTALL_BRAND_NAME-}" ]; then
    ask BRAND_NAME "Service display name" "${BRAND_NAME:-VPN}"
fi
BRAND_NAME=${BRAND_NAME:-VPN}
printf '%s' "$BRAND_NAME" | grep -Eq '^[[:alnum:] ._()+-]{1,36}$' || fail "Invalid service name."
THEME=$(previous BOT_THEME)
PALETTE=$(previous BOT_PALETTE)
if [ -z "${INSTALL_BOT_TOKEN-}" ] || [ -n "${INSTALL_THEME-}" ]; then
    ask THEME "Menu style (cards/text)" "${THEME:-cards}"
fi
THEME=${THEME:-cards}
case "$THEME" in cards|text) ;; *) fail "Use cards or text for the menu style." ;; esac
if [ "$THEME" = cards ] && { [ -z "${INSTALL_BOT_TOKEN-}" ] || [ -n "${INSTALL_PALETTE-}" ]; }; then
    ask PALETTE "Card palette (ocean/forest/graphite)" "${PALETTE:-graphite}"
fi
PALETTE=${PALETTE:-graphite}
case "$PALETTE" in ocean|forest|graphite) ;; *) fail "Invalid card palette." ;; esac
ask OWNER_ID "Your Telegram ID (a number, e.g. from @userinfobot)" "$(previous BOT_OWNER_ID)"
printf '%s' "$OWNER_ID" | grep -Eq '^[0-9]+$' || fail "the Telegram ID must be a number."
ask SUPPORT_USERNAME "Support username, without @" "$(previous BOT_SUPPORT_USERNAME)"
SUPPORT_USERNAME=${SUPPORT_USERNAME#@}
printf '%s' "$SUPPORT_USERNAME" | grep -Eq '^[A-Za-z][A-Za-z0-9_]{3,31}$' || fail "invalid Telegram username."

say ""
MODE=$(previous DOBBY_ACCESS_MODE)
ask MODE "Access mode (sales/manual)" "${MODE:-sales}"
case "$MODE" in sales|manual) ;; *) fail "Use sales or manual";; esac
REQUESTS=0 OWNER_ONLY=0 PLAN_DAYS="" PLAN_RUB=""
if [ "$MODE" = manual ]; then
    prior=""
    if [ "$(previous DOBBY_ACCESS_MODE)" = manual ]; then prior=$(previous DOBBY_OWNER_ONLY); fi
    if [ -z "$prior" ] && [ "$(previous DOBBY_ACCESS_MODE)" = manual ]; then prior=0; fi
    ask OWNER_ONLY "Only the owner can interact with this bot (1/0)" "${prior:-1}"
    case "$OWNER_ONLY" in 0|1) ;; *) fail "Use 0 or 1";; esac
    if [ "$OWNER_ONLY" = 0 ]; then
        prior=$(previous DOBBY_ACCESS_REQUESTS)
        ask REQUESTS "Allow users to request access (1/0)" "${prior:-0}"
        case "$REQUESTS" in 0|1) ;; *) fail "Use 0 or 1";; esac
    fi
    YOOKASSA_SHOP_ID=$(previous DOBBY_YOOKASSA_SHOP_ID)
    YOOKASSA_SECRET_KEY=$(previous DOBBY_YOOKASSA_SECRET_KEY)
else
    if [ ! -f "$ENV_FILE" ]; then
        say "New databases start in preview. Payments and trials stay blocked."
        say "First plan: VPN, no traffic or device limits. Leave both blank to skip."
        ask PLAN_DAYS "Subscription length in days (1-3650)"
        ask PLAN_RUB "Price in whole RUB"
        if [ -n "$PLAN_DAYS$PLAN_RUB" ]; then
            case "$PLAN_DAYS" in ""|0*|*[!0-9]*) fail "Enter whole days from 1 to 3650.";; esac
            [ "${#PLAN_DAYS}" -le 4 ] && [ "$PLAN_DAYS" -le 3650 ] || fail "Maximum 3650 days."
            case "$PLAN_RUB" in ""|0*|*[!0-9]*) fail "Enter a positive price in whole RUB.";; esac
            [ "${#PLAN_RUB}" -le 8 ] || fail "Maximum 99999999 RUB."
        fi
    elif [ -n "${INSTALL_PLAN_DAYS-}${INSTALL_PLAN_RUB-}" ]; then
        say "Existing configuration. Manage plans in the bot. First-plan inputs ignored."
    fi

    say "2. YooKassa (leave empty to set it up later in the bot)"
    ask YOOKASSA_SHOP_ID "Shop ID" "$(previous DOBBY_YOOKASSA_SHOP_ID)"
    YOOKASSA_SECRET_KEY=""
    if [ -n "$YOOKASSA_SHOP_ID" ]; then
        OLD_SECRET=""
        if [ "$YOOKASSA_SHOP_ID" = "$(previous DOBBY_YOOKASSA_SHOP_ID)" ]; then OLD_SECRET=$(previous DOBBY_YOOKASSA_SECRET_KEY); fi
        ask YOOKASSA_SECRET_KEY "Secret key (test_... for a test shop, blank keeps current)" "$OLD_SECRET" secret
        case "$YOOKASSA_SECRET_KEY" in test_*|live_*) ;; *) fail "the secret key starts with test_ or live_." ;; esac
    fi

fi
say ""
say "3. The VPN server (from the team; leave the host empty to connect it later)"
ask SFTP_HOST "SFTP host (from the team)" "$(previous DOBBY_SFTP_HOST)"
SFTP_PORT=22 SFTP_USER="" SFTP_HOST_KEY="" SUBSCRIPTION_URL="https://sub.example.invalid/{id}"
if [ -n "$SFTP_HOST" ]; then
    OLD_PORT=$(previous DOBBY_SFTP_PORT)
    OLD_KEY=$(previous DOBBY_SFTP_HOST_KEY)
    OLD_URL=$(previous DOBBY_SUBSCRIPTION_URL_TEMPLATE)
    if [ "$SFTP_HOST" != "$(previous DOBBY_SFTP_HOST)" ]; then OLD_KEY=""; OLD_URL=""; fi
    ask SFTP_PORT "SFTP port" "${OLD_PORT:-22}"
    case "$SFTP_PORT" in *[!0-9]*) fail "Invalid port";; esac
    [ "$SFTP_PORT" -gt 0 ] && [ "$SFTP_PORT" -le 65535 ] || fail "Invalid port"
    if [ "$SFTP_PORT" != "$OLD_PORT" ]; then OLD_KEY=""; fi
    ask SFTP_USER "SFTP user (from the team)" "$(previous DOBBY_SFTP_USER)"
    [ -n "$SFTP_USER" ] || fail "the SFTP user is required: ask the team for it."
    printf '%s' "$SFTP_USER" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$' || fail "invalid SFTP user name."
    ask SFTP_HOST_KEY "Server host key (ssh-ed25519 AAAA...)" "$OLD_KEY"
    printf '%s' "$SFTP_HOST_KEY" | grep -Eq '^ssh-[a-z0-9-]+ [A-Za-z0-9+/=]+$' || fail "the host key looks like: ssh-ed25519 AAAA..."
    ask SUBSCRIPTION_URL "Subscription link, {id} is the key (https://.../keys/{id}/dobby.toml)" "$OLD_URL"
    case "$SUBSCRIPTION_URL" in https://*"{id}"*) ;; *) fail "the link must start with https:// and contain {id}." ;; esac
fi

if [ "$MODE" = manual ] && [ -n "$SFTP_HOST" ]; then
    prior_confirm=""
    if [ "$SFTP_HOST" = "$(previous DOBBY_SFTP_HOST)" ] && [ "$SFTP_USER" = "$(previous DOBBY_SFTP_USER)" ] && [ "$SFTP_HOST_KEY" = "$(previous DOBBY_SFTP_HOST_KEY)" ] && [ "$SFTP_PORT" = "$(previous DOBBY_SFTP_PORT)" ]; then
        prior_confirm=$(previous DOBBY_ISOLATED_LIST)
    fi
    ask ISOLATED_LIST "Provider confirmed separate account list (yes/no)" "${prior_confirm:-no}"
    [ "$ISOLATED_LIST" = yes ] || fail "Provider must isolate this bot's list before SFTP setup"
fi


# Write bot/.env: from the example on the first run, keeping generated secrets on a rerun.
umask 077
if [ "$MODE" = sales ]; then
    brand=data/assets/brand
    docs=${INSTALL_DOCUMENTS_DIR:-$brand}
    if [ -f "$docs/terms.html" ] || [ -f "$docs/privacy.html" ]; then
        need python3 "Install Python 3 to validate documents."
        python3 -I bot/src/core/public_docs.py "$docs" "$brand"
        say "Validated supplied customer documents"
    fi
fi
mkdir -p "$DATA_DIR"
destination=$ENV_FILE
ENV_FILE=$(mktemp bot/.env.setup.XXXXXXXX)
trap 'rm -f "$ENV_FILE" "$ENV_FILE.tmp"' EXIT
if [ -f "$destination" ]; then cp "$destination" "$ENV_FILE"; else cp bot/.env.example "$ENV_FILE"; fi
keep_or() { v=$(current "$1"); case "$v" in ""|change_me) printf '%s' "$2" ;; *) printf '%s' "$v" ;; esac; }

DB_PASSWORD=$(keep_or DATABASE_PASSWORD "$(random_hex 24)")
set_env APP_CRYPT_KEY "$(keep_or APP_CRYPT_KEY "$(random_b64)")"
set_env BOT_SECRET_TOKEN "$(keep_or BOT_SECRET_TOKEN "$(random_hex 32)")"
set_env DATABASE_PASSWORD "$DB_PASSWORD"
set_env POSTGRES_PASSWORD "$DB_PASSWORD"
if [ ! -f "$destination" ] && [ -n "$PLAN_DAYS" ]; then
    set_env DOBBY_FIRST_PLAN_DAYS "$PLAN_DAYS"
    set_env DOBBY_FIRST_PLAN_RUB "$PLAN_RUB"
fi
set_env BOT_TOKEN "$BOT_TOKEN"
set_env BOT_BRAND_NAME "$BRAND_NAME"
set_env BOT_THEME "$THEME"
set_env BOT_PALETTE "$PALETTE"
set_env BOT_OWNER_ID "$OWNER_ID"
set_env BOT_SUPPORT_USERNAME "$SUPPORT_USERNAME"
set_env DOBBY_ACCESS_MODE "$MODE"
set_env DOBBY_OWNER_ONLY "$OWNER_ONLY"
set_env DOBBY_ACCESS_REQUESTS "$REQUESTS"
set_env DOBBY_ISOLATED_LIST "${ISOLATED_LIST:-no}"
set_env DOBBY_YOOKASSA_SHOP_ID "$YOOKASSA_SHOP_ID"
set_env DOBBY_YOOKASSA_SECRET_KEY "$YOOKASSA_SECRET_KEY"
set_env DOBBY_SFTP_HOST "$SFTP_HOST"
set_env DOBBY_SFTP_PORT "$SFTP_PORT"
set_env DOBBY_SFTP_USER "$SFTP_USER"
set_env DOBBY_SFTP_HOST_KEY "$SFTP_HOST_KEY"
set_env DOBBY_SUBSCRIPTION_URL_TEMPLATE "$SUBSCRIPTION_URL"
set_env UVICORN_RELOAD_ENABLED false
chmod 600 "$ENV_FILE"

# The bot's own SSH key for the VPN server's SFTP account. The private key never leaves here.
if [ ! -f "$DATA_DIR/sftp_key" ]; then
    ssh-keygen -q -t ed25519 -N "" -C "starterkit-bot" -f "$DATA_DIR/sftp_key"
    chmod 644 "$DATA_DIR/sftp_key.pub"
fi

test -s "$DATA_DIR/sftp_key.pub" || fail "Missing public key"
mv "$ENV_FILE" "$destination"
trap - EXIT
if [ "${INSTALL_NO_START-}" = 1 ]; then
    say "Files written (not started: INSTALL_NO_START=1)."
    exit 0
fi

say ""
say "Building and starting the bot (a few minutes the first time)..."
seller_compose() {
    if grep -q '^DATABASE_SQLITE_PATH=.' bot/.env; then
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
seller_compose config -q
seller_compose up -d --build remnashop

printf 'Waiting for the bot'
i=0
until seller_compose exec -T remnashop python -c 'import os, urllib.request; urllib.request.urlopen("http://127.0.0.1:"+os.getenv("APP_PORT","5000")+"/health",timeout=2)' >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -le 90 ] || { say ""; fail "the bot did not start in 3 minutes. See: docker compose logs remnashop"; }
    printf '.'
    sleep 2
done
say " started."
if ! grep -q '^DATABASE_SQLITE_PATH=.' bot/.env; then
    seller_compose up -d --no-build remnashop-taskiq-worker remnashop-taskiq-scheduler
fi
say ""
if [ "$MODE" = manual ]; then
    say "Check /start as owner. Run sh scripts/doctor.sh before granting access."
else
say "Services started. Check /start and /access as owner. Existing settings are preserved."
say "After two minutes run sh scripts/doctor.sh and follow docs/admin.md before sales."
fi
say ""
say "The VPN server is set up by the team that runs it, not by you: they install the part"
say "that receives the bot's key list. Send them this public key (it is not a secret):"
say ""
cat "$DATA_DIR/sftp_key.pub"
say ""
if [ -z "$SFTP_HOST" ]; then
    say "They reply with the SFTP host, port, user, host key and the link template;"
    say "then run sh install.sh again and enter them."
fi
