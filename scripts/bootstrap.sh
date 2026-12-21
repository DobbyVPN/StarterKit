#!/bin/sh
# Host preparation only. Never run implicitly on an existing seller host.
set -eu
fail() { echo "$*" >&2; exit 1; }
case "${1-}" in
    --check|--install) ;;
    *) fail "Use --check for a dry run or --install on a clean host." ;;
esac
[ -r /etc/os-release ] || fail "Requires Ubuntu or Debian."
. /etc/os-release
case "$ID:${VERSION_CODENAME-}" in
    ubuntu:noble|ubuntu:jammy|debian:bookworm|debian:trixie) ;;
    *) fail "Supported hosts: Ubuntu 22.04/24.04 or Debian 12/13." ;;
esac
echo "Host $ID $VERSION_CODENAME. Requires Git, OpenSSH client, OpenSSL, Python 3 and Docker Compose."
if command -v docker >/dev/null; then
    docker compose version >/dev/null && docker info >/dev/null ||
        fail "Existing Docker needs attention. Check daemon access and Compose."
    engine=existing
else
    engine=new
    for package in containerd runc podman-docker docker.io docker-ce; do
        if [ "$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true)" = "install ok installed" ]; then
            fail "Existing container runtime detected. Configure Docker manually."
        fi
    done
    [ ! -e /var/lib/docker ] || fail "Existing Docker data. Inspect before installing."
    echo "Will add the signed Docker apt repository and install Engine and Compose."
fi
[ "$1" = --install ] || exit 0
[ "$(id -u)" = 0 ] || fail "Run --install as root."
[ -d /run/systemd/system ] || fail "Use a systemd VPS."
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends git openssh-client openssl ca-certificates curl python3
if [ "$engine" = new ]; then
    install -d -m 0755 /etc/apt/keyrings
    key=/etc/apt/keyrings/starterkit-docker.asc
    repo=/etc/apt/sources.list.d/starterkit-docker.list
    base=https://download.docker.com/linux/$ID
    tmp=$(mktemp -d)
    trap 'rm -rf "$tmp"' EXIT
    curl -fsS --proto '=https' "$base/gpg" -o "$tmp/key"
    printf 'deb [arch=%s signed-by=%s] %s %s stable\n' "$(dpkg --print-architecture)" "$key" "$base" "$VERSION_CODENAME" > "$tmp/list"
    for item in "$key" "$repo"; do
        src="$tmp/key"
        if [ "$item" = "$repo" ]; then src="$tmp/list"; fi
        if [ -e "$item" ]; then
            cmp -s "$item" "$src" || fail "Refusing to overwrite $item"
        else
            install -m 0644 "$src" "$item"
        fi
    done
    apt-get update
    apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    systemctl enable --now docker
fi
sh "$(dirname "$0")/preflight.sh"
