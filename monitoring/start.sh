#!/bin/sh
set -eu
# The container has no host network, host D-Bus or shared Dobby state.
test -f /.dockerenv
test -c /dev/net/tun
export GOMEMLIMIT=96MiB GOMAXPROCS=2
export DOBBY_LOG_ROOT=/var/log/monitor
mkdir -m 700 "$DOBBY_LOG_ROOT"
export DOBBY_LOG_PATH="$DOBBY_LOG_ROOT/backend.jsonl"
export DOBBY_CLI_LOG_PATH="$DOBBY_LOG_ROOT/cli.jsonl"
test -r /run/secrets/service.toml
test -d /out
mkdir -p /run/dbus /run/dobbyvpn /run/systemd/resolve
chown systemd-resolve:systemd-resolve /run/systemd/resolve
dbus-daemon --system --fork
/usr/lib/systemd/systemd-resolved >/dev/null 2>&1 &
resolver=$!
ready() {
    pid=$1
    shift
    n=0
    until timeout 4 "$@" >/dev/null 2>&1; do
        kill -0 "$pid"
        n=$((n + 1))
        [ "$n" -lt 12 ] || exit 1
        sleep 1
    done
}
ready "$resolver" resolvectl status
resolvectl dns eth0 "${UPLINK_DNS:?}"
resolvectl default-route eth0 yes
grep -Fxq 'nameserver 127.0.0.53' /etc/resolv.conf
/opt/dobbyvpn/bin/dobbyvpn-backend >/dev/null 2>&1 &
backend=$!
ready "$backend" dobby-cli snapshot
if [ -n "${SEQUENCE_FILE:-}" ]; then
    exec python3 -B /sequence.py
fi
exec python3 -B /probe.py
