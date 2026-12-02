#!/bin/sh
# End to end on a throwaway Linux machine (root, systemd, sshd): install, upload as the bot,
# check the rules and the bot account's limits, uninstall. Salt is a stub that records calls.
#
#   sudo sh server/tests/e2e.sh /path/to/StarterKit
set -eu

REPO=$(cd "${1:?path to the StarterKit checkout}" && pwd)
WORK=$(mktemp -d /tmp/dobby-keys-e2e.XXXXXX)
USER_NAME=e2ebot
CALLS=$WORK/salt-calls
PASS=0
FAIL=0

ok() { PASS=$((PASS + 1)); echo "  ok   $*"; }
bad() { FAIL=$((FAIL + 1)); echo "  FAIL $*"; }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
calls() { [ -f "$CALLS" ] && wc -l < "$CALLS" | tr -d ' ' || echo 0; }
wait_calls() {
    i=0
    while [ "$(calls)" -lt "$1" ] && [ $i -lt 50 ]; do sleep 0.2; i=$((i + 1)); done
    sleep 1  # and give a wrong extra run the chance to show up
}

echo "== setup"
ssh-keygen -q -t ed25519 -N "" -C e2e-bot -f "$WORK/bot_key"
cat > "$WORK/salt-stub" <<EOF
#!/bin/sh
# Records each call with the generation Salt would read.
python3 -c "import json;print(json.load(open('/etc/dobby/guests/users.json'))['generation'])" >> $CALLS
EOF
chmod 755 "$WORK/salt-stub"
cp -r "$REPO/server" "$WORK/server"
sh "$WORK/server/install.sh" install --user "$USER_NAME" --key "$(cat "$WORK/bot_key.pub")" >/dev/null
sed -i "s#^DOBBY_KEYS_SALT_COMMAND=.*#DOBBY_KEYS_SALT_COMMAND=$WORK/salt-stub#" /etc/default/dobby-keys
HOST_KEY=$(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)

# The bot's own uploader (bot/src/infrastructure/dobby/sftp_exporter.py) in a venv.
python3 -m venv "$WORK/venv" >/dev/null
"$WORK/venv/bin/pip" -q install asyncssh loguru >/dev/null 2>&1
mkdir -p "$WORK/botpkg"
cp "$REPO/bot/src/infrastructure/dobby/sftp_exporter.py" "$WORK/botpkg/sftp_exporter.py"
printf 'class UserExporter:\n    pass\n' > "$WORK/botpkg/exporter.py"
sed -i 's/^from \.exporter import UserExporter/from exporter import UserExporter/' "$WORK/botpkg/sftp_exporter.py"
upload() {  # upload GENERATION KEY... ; "raw:TEXT" uploads TEXT as is
    case "$1" in
        raw:*) content=${1#raw:} ;;
        *) gen=$1; shift
           content=$(python3 -c 'import json,sys;print(json.dumps({"schema":1,"generation":int(sys.argv[1]),"users":sys.argv[2:]}))' "$gen" "$@") ;;
    esac
    CONTENT="$content" HOST_KEY="$HOST_KEY" "$WORK/venv/bin/python" - "$WORK/botpkg" "$WORK/bot_key" "$USER_NAME" <<'PY'
import asyncio, os, sys
sys.path.insert(0, sys.argv[1])
from sftp_exporter import JumpHost, SftpUserExporter
from pathlib import Path
jump = None
if os.environ.get("JUMP_USER"):
    jump = JumpHost("127.0.0.1", 22, os.environ["JUMP_USER"], os.environ["HOST_KEY"])
e = SftpUserExporter("127.0.0.1", 22, sys.argv[3], Path(sys.argv[2]), os.environ["HOST_KEY"], jump=jump)
asyncio.run(e.export(os.environ["CONTENT"].encode()))
PY
}

A=$(printf 'a%.0s' $(seq 32)); B=$(printf 'b%.0s' $(seq 32)); C=$(printf 'c%.0s' $(seq 32))

echo "== rules"
upload 1000 "$A" "$B"; wait_calls 1
check "a new list is applied once, by Salt, within seconds" '[ "$(calls)" = 1 ]'
check "Salt reads the accepted list" 'grep -q "\"users\": \[\"$A\", \"$B\"\]" /etc/dobby/guests/users.json'
upload 1000 "$A" "$B"; wait_calls 2
check "an identical repeat does nothing" '[ "$(calls)" = 1 ]'
upload 2000; wait_calls 2
check "an empty list is refused" '[ "$(calls)" = 1 ]'
upload "raw:not json"; wait_calls 2
check "an invalid file is refused" '[ "$(calls)" = 1 ]'
upload 900 "$C"; wait_calls 2
check "an older generation is refused" '[ "$(calls)" = 1 ]'
check "the refusals are in the journal" 'journalctl -u dobby-keys.service --no-pager | grep -q "older than 1000"'
upload 3000 "$A"; wait_calls 2
check "the next generation is applied" '[ "$(calls)" = 2 ] && [ "$(tail -1 "$CALLS")" = 3000 ]'

echo "== an upload while the watcher is down is applied at start"
systemctl stop dobby-keys.path
upload 4000 "$B"; sleep 1
check "nothing ran while stopped" '[ "$(calls)" = 2 ]'
systemctl start dobby-keys.path dobby-keys.service; wait_calls 3
check "applied at start" '[ "$(calls)" = 3 ] && [ "$(tail -1 "$CALLS")" = 4000 ]'

echo "== a burst of uploads does not stop the sync"
for g in 4001 4002 4003 4004 4005 4006 4007 4008 4009 4010; do upload "raw:{\"bad\": $g}" >/dev/null 2>&1; done
sleep 2
check "the watcher survives 10 uploads in a row" 'systemctl is-active --quiet dobby-keys.path && ! systemctl is-failed --quiet dobby-keys.service'
upload 4100 "$A"; wait_calls 4
check "and still applies the next list" '[ "$(tail -1 "$CALLS")" = 4100 ]'

echo "== nobody else on the server can write the list"
useradd --system --no-create-home --shell /usr/sbin/nologin e2eother 2>/dev/null || true
check "another local user cannot write inbox/" '! runuser -u e2eother -- sh -c "echo x > /srv/dobby-bot/inbox/users.json.tmp" 2>/dev/null'
userdel e2eother

echo "== the bot account"
SSH="ssh -i $WORK/bot_key -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR $USER_NAME@127.0.0.1"
SFTP="sftp -i $WORK/bot_key -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -b - $USER_NAME@127.0.0.1"
check "no shell or commands" '! $SSH id 2>/dev/null | grep -q uid'
check "no port forwarding" '! timeout 10 $SSH -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18022:127.0.0.1:22 2>/dev/null'
check "cannot list inbox/" '! echo "ls inbox" | $SFTP >/dev/null 2>&1'
check "cannot read the list back" '! echo "get inbox/users.json $WORK/stolen" | $SFTP >/dev/null 2>&1 || [ ! -s "$WORK/stolen" ]'
check "cannot reach files outside the chroot" '! echo "get /etc/passwd $WORK/passwd" | $SFTP >/dev/null 2>&1'
check "cannot delete the list" '! echo "rm inbox/users.json" | $SFTP >/dev/null 2>&1'
check "cannot make links" '! echo "symlink /etc/shadow inbox/x" | $SFTP >/dev/null 2>&1'
check "cannot write outside inbox/" '! echo "put $WORK/bot_key.pub x" | $SFTP >/dev/null 2>&1'
check "plain sftp put + rename works too" 'printf "{\"schema\":1,\"generation\":5000,\"users\":[\"$C\"]}" > "$WORK/u.json" && printf "put %s inbox/users.json.tmp\nrename inbox/users.json.tmp inbox/users.json\n" "$WORK/u.json" | $SFTP >/dev/null && { wait_calls 5; [ "$(tail -1 "$CALLS")" = 5000 ]; }'
check "uploads land with mode 0200" '[ "$(stat -c %a /srv/dobby-bot/inbox/users.json)" = 200 ]'

echo "== through the ingress (here the same machine plays both)"
JUMP_NAME=e2ejump
JSSH="ssh -i $WORK/bot_key -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR $JUMP_NAME@127.0.0.1"
sh "$WORK/server/ingress-jump.sh" add --user "$JUMP_NAME" --key "$(cat "$WORK/bot_key.pub")" --to 127.0.0.1:22 --from 127.0.0.1 >/dev/null
JUMP_USER=$JUMP_NAME upload 6000 "$A" "$B"; wait_calls 6
check "the bot's upload passes through the ingress" '[ "$(tail -1 "$CALLS")" = 6000 ]'
check "the ingress account has no shell or commands" '! $JSSH id 2>/dev/null | grep -q uid'
check "it reaches the VPN server's SSH port" '[ "$(echo | timeout 10 $JSSH -W 127.0.0.1:22 2>/dev/null | head -c 7)" = "SSH-2.0" ]'
check "and nothing else" '[ -z "$(echo | timeout 10 $JSSH -W localhost:22 2>/dev/null | head -c 7)" ]'
check "its key file is root's" '[ "$(stat -c %U /var/lib/$JUMP_NAME/.ssh/authorized_keys)" = root ]'
sh "$WORK/server/ingress-jump.sh" add --user "$JUMP_NAME" --key "$(cat "$WORK/bot_key.pub")" --to 127.0.0.1:22 --from 192.0.2.1 >/dev/null
check "from another address it is refused" '! JUMP_USER=$JUMP_NAME upload 7000 "$C" >/dev/null 2>&1'
sh "$WORK/server/ingress-jump.sh" remove --user "$JUMP_NAME" >/dev/null
check "remove leaves nothing" '! id "$JUMP_NAME" >/dev/null 2>&1 && [ ! -e /var/lib/$JUMP_NAME ]'

echo "== uninstall"
sh "$WORK/server/install.sh" uninstall --user "$USER_NAME" >/dev/null
check "units gone" '! systemctl cat dobby-keys.path >/dev/null 2>&1 && ! systemctl cat dobby-keys.service >/dev/null 2>&1'
check "files gone" '[ ! -e /srv/dobby-bot ] && [ ! -e /usr/local/libexec/dobby-keys-apply ] && [ ! -e /etc/default/dobby-keys ] && [ ! -e /etc/dobby-keys ] && [ ! -e /etc/ssh/sshd_config.d/50-dobby-keys.conf ] && [ ! -e /var/lib/dobby-keys ] && [ ! -e /etc/dobby/guests/users.json ]'
check "user gone" '! id "$USER_NAME" >/dev/null 2>&1'
check "sshd still valid and running" 'sshd -t && systemctl is-active --quiet ssh'

rm -rf "$WORK"
echo "== $PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
