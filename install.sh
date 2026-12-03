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
# INSTALL_SFTP_HOST_KEY, INSTALL_SFTP_JUMP_HOST, INSTALL_SFTP_JUMP_PORT, INSTALL_SFTP_JUMP_USER,
# INSTALL_SFTP_JUMP_HOST_KEY, INSTALL_SUBSCRIPTION_URL. INSTALL_NO_START=1 writes the files without starting Docker.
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
    if [ -n "$default" ]; then question="$question [$default]"; fi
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
    need docker "See https://docs.docker.com/engine/install/"
    docker compose version >/dev/null 2>&1 || fail "the Docker Compose plugin is missing."
fi

if [ -f "$ENV_FILE" ] && [ -z "${INSTALL_BOT_TOKEN-}" ]; then
    ask REPLACE "bot/.env exists already. Write it again? Keys and passwords are kept (y/N)"
    case "$REPLACE" in y|Y|yes) ;; *) say "Nothing changed."; exit 0 ;; esac
fi

say "StarterKit setup. Press Enter to accept a [default]."
say ""
say "1. The bot (create it in @BotFather)"
ask BOT_TOKEN "Bot token" "" secret
printf '%s' "$BOT_TOKEN" | grep -Eq '^[0-9]+:[A-Za-z0-9_-]{30,}$' || fail "this does not look like a bot token."
ask OWNER_ID "Your Telegram ID (a number, e.g. from @userinfobot)"
printf '%s' "$OWNER_ID" | grep -Eq '^[0-9]+$' || fail "the Telegram ID must be a number."
ask SUPPORT_USERNAME "Support username, without @"
SUPPORT_USERNAME=${SUPPORT_USERNAME#@}
printf '%s' "$SUPPORT_USERNAME" | grep -Eq '^[A-Za-z][A-Za-z0-9_]{3,31}$' || fail "invalid Telegram username."

say ""
say "2. YooKassa (leave empty to set it up later in the bot)"
ask YOOKASSA_SHOP_ID "Shop ID"
YOOKASSA_SECRET_KEY=""
if [ -n "$YOOKASSA_SHOP_ID" ]; then
    ask YOOKASSA_SECRET_KEY "Secret key (test_... for a test shop)" "" secret
    case "$YOOKASSA_SECRET_KEY" in test_*|live_*) ;; *) fail "the secret key starts with test_ or live_." ;; esac
fi

say ""
say "3. The VPN server (from the team; leave the host empty to connect it later)"
ask SFTP_HOST "SFTP host (the VPN server's tunnel address when it is reached through the ingress)"
SFTP_PORT=22 SFTP_USER="" SFTP_HOST_KEY="" SUBSCRIPTION_URL="https://sub.example.invalid/{id}"
SFTP_JUMP_HOST="" SFTP_JUMP_PORT=22 SFTP_JUMP_USER="" SFTP_JUMP_HOST_KEY=""
if [ -n "$SFTP_HOST" ]; then
    ask SFTP_PORT "SFTP port" 22
    ask SFTP_USER "SFTP user (from the team)" "$(previous DOBBY_SFTP_USER)"
    [ -n "$SFTP_USER" ] || fail "the SFTP user is required: ask the team for it."
    printf '%s' "$SFTP_USER" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$' || fail "invalid SFTP user name."
    ask SFTP_HOST_KEY "Server host key (ssh-ed25519 AAAA...)"
    printf '%s' "$SFTP_HOST_KEY" | grep -Eq '^ssh-[a-z0-9-]+ [A-Za-z0-9+/=]+$' || fail "the host key looks like: ssh-ed25519 AAAA..."
    ask SFTP_JUMP_HOST "Ingress host to go through (empty: the VPN server is reached directly)"
    if [ -n "$SFTP_JUMP_HOST" ]; then
        ask SFTP_JUMP_PORT "Ingress SSH port" 22
        ask SFTP_JUMP_USER "Ingress user (from the team)" "$(previous DOBBY_SFTP_JUMP_USER)"
        [ -n "$SFTP_JUMP_USER" ] || fail "the ingress user is required: ask the team for it."
        printf '%s' "$SFTP_JUMP_USER" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$' || fail "invalid ingress user name."
        ask SFTP_JUMP_HOST_KEY "Ingress host key (ssh-ed25519 AAAA...)"
        printf '%s' "$SFTP_JUMP_HOST_KEY" | grep -Eq '^ssh-[a-z0-9-]+ [A-Za-z0-9+/=]+$' || fail "the host key looks like: ssh-ed25519 AAAA..."
    fi
    ask SUBSCRIPTION_URL "Subscription link, {id} is the key (https://.../keys/{id}/dobby.toml)"
    case "$SUBSCRIPTION_URL" in https://*"{id}"*) ;; *) fail "the link must start with https:// and contain {id}." ;; esac
fi

# Write bot/.env: from the example on the first run, keeping generated secrets on a rerun.
umask 077
mkdir -p "$DATA_DIR"
if [ ! -f "$ENV_FILE" ]; then
    cp bot/.env.example "$ENV_FILE"
fi
keep_or() { v=$(current "$1"); case "$v" in ""|change_me) printf '%s' "$2" ;; *) printf '%s' "$v" ;; esac; }

DB_PASSWORD=$(keep_or DATABASE_PASSWORD "$(random_hex 24)")
set_env APP_CRYPT_KEY "$(keep_or APP_CRYPT_KEY "$(random_b64)")"
set_env BOT_SECRET_TOKEN "$(keep_or BOT_SECRET_TOKEN "$(random_hex 32)")"
set_env DATABASE_PASSWORD "$DB_PASSWORD"
set_env POSTGRES_PASSWORD "$DB_PASSWORD"
set_env BOT_TOKEN "$BOT_TOKEN"
set_env BOT_OWNER_ID "$OWNER_ID"
set_env BOT_SUPPORT_USERNAME "$SUPPORT_USERNAME"
set_env DOBBY_YOOKASSA_SHOP_ID "$YOOKASSA_SHOP_ID"
set_env DOBBY_YOOKASSA_SECRET_KEY "$YOOKASSA_SECRET_KEY"
set_env DOBBY_SFTP_HOST "$SFTP_HOST"
set_env DOBBY_SFTP_PORT "$SFTP_PORT"
set_env DOBBY_SFTP_USER "$SFTP_USER"
set_env DOBBY_SFTP_HOST_KEY "$SFTP_HOST_KEY"
set_env DOBBY_SFTP_JUMP_HOST "$SFTP_JUMP_HOST"
set_env DOBBY_SFTP_JUMP_PORT "$SFTP_JUMP_PORT"
set_env DOBBY_SFTP_JUMP_USER "$SFTP_JUMP_USER"
set_env DOBBY_SFTP_JUMP_HOST_KEY "$SFTP_JUMP_HOST_KEY"
set_env DOBBY_SUBSCRIPTION_URL_TEMPLATE "$SUBSCRIPTION_URL"
set_env UVICORN_RELOAD_ENABLED false
chmod 600 "$ENV_FILE"

# The bot's own SSH key for the VPN server's SFTP account. The private key never leaves here.
if [ ! -f "$DATA_DIR/sftp_key" ]; then
    ssh-keygen -q -t ed25519 -N "" -C "starterkit-bot" -f "$DATA_DIR/sftp_key"
    chmod 644 "$DATA_DIR/sftp_key.pub"
fi

if [ "${INSTALL_NO_START-}" = 1 ]; then
    say "Files written (not started: INSTALL_NO_START=1)."
    exit 0
fi

say ""
say "Building and starting the bot (a few minutes the first time)..."
docker compose up -d --build

printf 'Waiting for the bot'
i=0
until docker compose logs remnashop 2>/dev/null | grep -q "Receiving Telegram updates\|Uvicorn running"; do
    i=$((i + 1))
    [ "$i" -le 90 ] || { say ""; fail "the bot did not start in 3 minutes. See: docker compose logs remnashop"; }
    printf '.'
    sleep 2
done
say " started."
say ""
say "Done. Open your bot in Telegram and send /start."
say ""
say "The VPN server is set up by the team that runs it, not by you: they install the part"
say "that receives the bot's key list. Send them this public key (it is not a secret):"
say ""
cat "$DATA_DIR/sftp_key.pub"
say ""
if [ -z "$SFTP_HOST" ]; then
    say "They reply with the SFTP host, port, user, host key, the ingress to go through"
    say "and the link template;"
    say "then run sh install.sh again and enter them."
fi
