#!/bin/sh
# Lets the bot reach the VPN server through the seller's ingress. Run as root on the ingress;
# safe to rerun.
#
#   sh ingress-jump.sh add --user <name> --key "ssh-ed25519 AAAA... starterkit-bot" \
#       --to <VPN tunnel address>:22 [--from <bot address>]
#   sh ingress-jump.sh remove --user <name>
#
# It creates one account whose only right is to open a connection to the VPN server's SSH port:
# no shell, no commands, no other destination, no agent, X11 or reverse forwarding. The limits are
# options on the key line in authorized_keys, so sshd_config and the firewall are not changed.
# The key file belongs to root: the account cannot change its own limits.
set -eu

ACTION=${1-}
shift || true
USER_NAME=""
KEY=""
TO=""
FROM=""
while [ $# -gt 0 ]; do
    case "$1" in
        --user) USER_NAME=$2; shift 2 ;;
        --key) KEY=$2; shift 2 ;;
        --to) TO=$2; shift 2 ;;
        --from) FROM=$2; shift 2 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

HOME_DIR=/var/lib/$USER_NAME

fail() { echo "Error: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || fail "run as root"
[ -n "$USER_NAME" ] || fail "--user is required: the account name agreed with the bot's owner"
printf '%s' "$USER_NAME" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$' || fail "invalid user name"

add() {
    printf '%s' "$KEY" | grep -Eq '^ssh-[a-z0-9-]+ [A-Za-z0-9+/=]+( .*)?$' || fail "--key must be the bot's public key"
    printf '%s' "$TO" | grep -Eq '^[A-Za-z0-9.:-]+:[0-9]+$' || fail "--to must be <VPN server address>:<port>"
    [ -z "$FROM" ] || printf '%s' "$FROM" | grep -Eq '^[A-Za-z0-9.:/*,-]+$' || fail "invalid --from"

    id "$USER_NAME" >/dev/null 2>&1 ||
        useradd --system --home-dir "$HOME_DIR" --no-create-home --shell /usr/sbin/nologin "$USER_NAME"
    passwd -l "$USER_NAME" >/dev/null

    # Home and key file belong to root: sshd accepts that, and the account cannot edit them.
    install -d -o root -g root -m 0755 "$HOME_DIR" "$HOME_DIR/.ssh"
    options="restrict,port-forwarding,permitopen=\"$TO\",command=\"/usr/sbin/nologin\""
    [ -z "$FROM" ] || options="$options,from=\"$FROM\""
    printf '%s %s\n' "$options" "$KEY" > "$HOME_DIR/.ssh/authorized_keys"
    chmod 0644 "$HOME_DIR/.ssh/authorized_keys"

    forwarding=$(sshd -T 2>/dev/null | awk '$1 == "allowtcpforwarding" { print $2 }')
    case "$forwarding" in
        no|remote) echo "Warning: sshd has AllowTcpForwarding $forwarding; the bot cannot pass until it allows local forwarding." >&2 ;;
    esac
    echo "Done: $USER_NAME may only connect to $TO."
    echo "Give the bot's owner this host's SSH host key:"
    cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub
}

remove() {
    # Close its open connections first: userdel refuses a user that still has processes.
    pkill -u "$USER_NAME" 2>/dev/null || true
    i=0
    while pgrep -u "$USER_NAME" >/dev/null 2>&1 && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
    if id "$USER_NAME" >/dev/null 2>&1; then
        userdel "$USER_NAME"
    fi
    rm -rf "$HOME_DIR"
    echo "Removed $USER_NAME."
}

case "$ACTION" in
    add) add ;;
    remove) remove ;;
    *) echo "Usage: sh ingress-jump.sh add --user NAME --key KEY --to HOST:PORT [--from ADDRESS] | remove --user NAME" >&2; exit 2 ;;
esac
