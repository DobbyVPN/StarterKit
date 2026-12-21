#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bot"
cp install.sh "$tmp"
cp bot/.env.example "$tmp/bot"
cd "$tmp"
export INSTALL_NO_START=1 INSTALL_BOT_TOKEN=123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 INSTALL_OWNER_ID=123456 INSTALL_SUPPORT_USERNAME=demo_help
run_setup() { sh install.sh </dev/null >/dev/null; }
run_setup
cp data/bot/sftp_key old
(INSTALL_YOOKASSA_SHOP_ID=1234 INSTALL_YOOKASSA_SECRET_KEY=test_dummy INSTALL_SFTP_HOST=example.invalid INSTALL_SFTP_PORT=1234 INSTALL_SFTP_USER=demo INSTALL_SFTP_HOST_KEY="$(cut -d' ' -f1,2 data/bot/sftp_key.pub)" INSTALL_SUBSCRIPTION_URL="https://example.invalid/{id}" run_setup)
grep -q '^DOBBY_SFTP_HOST=example.invalid' bot/.env
cp bot/.env expected
run_setup
cmp old data/bot/sftp_key
cmp expected bot/.env
if (INSTALL_SFTP_PORT=99999 run_setup) 2>/dev/null; then exit 1; fi
cmp expected bot/.env
if (INSTALL_SFTP_HOST=another.invalid run_setup) 2>/dev/null; then exit 1; fi
if (INSTALL_YOOKASSA_SHOP_ID=2345 run_setup) 2>/dev/null; then exit 1; fi
cmp expected bot/.env
