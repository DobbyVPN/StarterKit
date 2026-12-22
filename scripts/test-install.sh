#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
validator="$PWD/bot/src/core/public_docs.py"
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

# A fresh seller may skip the plan. Invalid or incomplete answers never write secrets.
mkdir fresh fresh/bot
cp install.sh fresh/
cp bot/.env.example fresh/bot/
cd fresh
for pair in '0 199' '30 0' '1 -2' '3651 1' '1 100000000' '1 abc' '30' ; do
    set -- $pair
    if (INSTALL_PLAN_DAYS=$1 INSTALL_PLAN_RUB=${2-} run_setup) 2>/dev/null; then exit 1; fi
    test ! -f bot/.env
done
(INSTALL_PLAN_DAYS=30 INSTALL_PLAN_RUB=199 run_setup)
grep -qx DOBBY_FIRST_PLAN_DAYS=30 bot/.env
grep -qx DOBBY_FIRST_PLAN_RUB=199 bot/.env
cp bot/.env expected
(INSTALL_PLAN_DAYS=90 INSTALL_PLAN_RUB=999 run_setup)
cmp expected bot/.env

(INSTALL_MODE=manual run_setup)
grep -qx DOBBY_OWNER_ONLY=1 bot/.env
grep -qx DOBBY_ACCESS_REQUESTS=0 bot/.env
cp bot/.env expected
run_setup
cmp expected bot/.env
if (INSTALL_OWNER_ONLY=oops run_setup) 2>/dev/null; then exit 1; fi
(INSTALL_OWNER_ONLY=0 INSTALL_REQUESTS=1 run_setup)
grep -qx DOBBY_OWNER_ONLY=0 bot/.env
grep -qx DOBBY_ACCESS_REQUESTS=1 bot/.env
cd ..
if (INSTALL_MODE=manual run_setup) 2>/dev/null; then exit 1; fi
(INSTALL_MODE=manual INSTALL_ISOLATED_LIST=yes run_setup)
grep -qx DOBBY_ISOLATED_LIST=yes bot/.env

# Independent new seller, no network or production data.
mkdir -p "$tmp/seller/bot"; cp install.sh "$tmp/seller"; cp bot/.env.example "$tmp/seller/bot"; cd "$tmp/seller"
mkdir -p bot/src/core legal
cp "$validator" bot/src/core/
export INSTALL_DOCUMENTS_DIR="$PWD/legal"
run_setup
test ! -e data/assets/brand/privacy.html
test ! -e data/assets/brand/terms.html
echo '<b>Offer</b>' > legal/terms.html
run_setup
cmp legal/terms.html data/assets/brand/terms.html
test ! -e data/assets/brand/privacy.html
echo '{{draft}}' > legal/privacy.html
if run_setup 2>/dev/null; then exit 1; fi
echo 'Privacy' > legal/privacy.html
run_setup
cmp legal/privacy.html data/assets/brand/privacy.html
cmp legal/terms.html data/assets/brand/terms.html
mv legal/terms.html expected-terms
echo 'Updated policy' > legal/privacy.html
run_setup
cmp expected-terms data/assets/brand/terms.html
cmp legal/privacy.html data/assets/brand/privacy.html
