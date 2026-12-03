#!/bin/sh
# Installs the bot's key-list receiver on the seller's VPN server. Run as root; safe to rerun.
#
#   sh install.sh install --user <name> --key "ssh-ed25519 AAAA... starterkit-bot"
#   sh install.sh uninstall --user <name>
#
# It creates:
#   - an SFTP-only account for the bot: chroot, no shell, no forwarding, its own key only; it may
#     write and rename files in inbox/, and cannot list, read, delete or link anything;
#   - dobby-keys.path + dobby-keys.service: when inbox/users.json changes (and once at boot),
#     /usr/local/libexec/dobby-keys-apply checks the list and runs Salt locally.
# Settings, e.g. the Salt command: /etc/default/dobby-keys.
set -eu

ACTION=${1-}
shift || true
USER_NAME=""
KEY=""
while [ $# -gt 0 ]; do
    case "$1" in
        --user) USER_NAME=$2; shift 2 ;;
        --key) KEY=$2; shift 2 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done

HERE=$(cd "$(dirname "$0")" && pwd)
CHROOT=/srv/dobby-bot
APPLY=/usr/local/libexec/dobby-keys-apply
SETTINGS=/etc/default/dobby-keys
KEYS_DIR=/etc/dobby-keys
SSHD_CONF=/etc/ssh/sshd_config.d/50-dobby-keys.conf
UNITS=/etc/systemd/system
OUTPUT=/etc/dobby/guests/users.json

fail() { echo "Error: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || fail "run as root"
[ -n "$USER_NAME" ] || fail "--user is required: the account name agreed with the bot's owner"
printf '%s' "$USER_NAME" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$' || fail "invalid user name"

reload_sshd() {
    sshd -t || fail "sshd configuration is invalid; nothing reloaded"
    systemctl reload ssh 2>/dev/null || systemctl reload sshd
}

install_all() {
    printf '%s' "$KEY" | grep -Eq '^ssh-[a-z0-9-]+ [A-Za-z0-9+/=]+( .*)?$' || fail "--key must be the bot's public key"

    # The bot's account: no home, no shell, no password.
    id "$USER_NAME" >/dev/null 2>&1 ||
        useradd --system --home-dir "$CHROOT" --no-create-home --shell /usr/sbin/nologin "$USER_NAME"

    # The chroot must belong to root and not be writable by the bot (sshd checks it).
    install -d -o root -g root -m 0755 "$CHROOT"
    # inbox/: only the bot may create and rename files there (w+x for the owner), not list
    # them (no r); nobody else on the server may write there.
    install -d -o "$USER_NAME" -g "$USER_NAME" -m 0300 "$CHROOT/inbox"

    install -d -o root -g root -m 0755 "$KEYS_DIR"
    printf '%s\n' "$KEY" > "$KEYS_DIR/$USER_NAME.pub"
    chmod 0644 "$KEYS_DIR/$USER_NAME.pub"

    # -u 0577: uploaded files get mode 0200, so the bot cannot read them back.
    # -p: only the requests needed to upload a file and rename it into place.
    cat > "$SSHD_CONF" <<EOF
# The bot's write-only SFTP account (StarterKit server/install.sh).
Match User $USER_NAME
    AuthorizedKeysFile $KEYS_DIR/%u.pub
    AuthenticationMethods publickey
    ChrootDirectory $CHROOT
    ForceCommand internal-sftp -u 0577 -p open,close,write,fsync,lstat,fstat,stat,realpath,rename,posix-rename,limits
    AllowTcpForwarding no
    AllowStreamLocalForwarding no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTunnel no
    PermitTTY no
    PermitUserRC no
EOF
    chmod 0644 "$SSHD_CONF"
    reload_sshd

    install -D -o root -g root -m 0755 "$HERE/dobby-keys-apply" "$APPLY"
    if [ ! -f "$SETTINGS" ]; then
        cat > "$SETTINGS" <<EOF
# dobby-keys-apply settings. The Salt state reads $OUTPUT.
DOBBY_KEYS_UPLOAD=$CHROOT/inbox/users.json
DOBBY_KEYS_OUTPUT=$OUTPUT
DOBBY_KEYS_SALT_COMMAND=salt-call --local --retcode-passthrough state.apply guests.accounts
EOF
    fi

    cat > "$UNITS/dobby-keys.service" <<EOF
[Unit]
Description=Apply the bot's key list with Salt (StarterKit)
After=network-online.target
# No start limit: a burst of uploads (repeats, invalid files) must not stop the sync. A run
# is cheap; Salt only runs for a new generation.
StartLimitIntervalSec=0

[Service]
Type=oneshot
EnvironmentFile=-$SETTINGS
StateDirectory=dobby-keys
StateDirectoryMode=0700
ExecStart=$APPLY

[Install]
# Also at boot: catches a list uploaded while the server or the service was down.
WantedBy=multi-user.target
EOF
    cat > "$UNITS/dobby-keys.path" <<EOF
[Unit]
Description=Watch the bot's key list (StarterKit)

[Path]
PathChanged=$CHROOT/inbox/users.json
Unit=dobby-keys.service

[Install]
WantedBy=paths.target
EOF
    systemctl daemon-reload
    systemctl enable --now dobby-keys.path >/dev/null
    systemctl enable dobby-keys.service >/dev/null
    systemctl start dobby-keys.service || true
    echo "Installed. The bot connects as '$USER_NAME' and writes inbox/users.json."
}

uninstall_all() {
    systemctl disable --now dobby-keys.path dobby-keys.service >/dev/null 2>&1 || true
    rm -f "$UNITS/dobby-keys.path" "$UNITS/dobby-keys.service" "$APPLY" "$SETTINGS" "$SSHD_CONF"
    systemctl daemon-reload
    if sshd -t 2>/dev/null; then systemctl reload ssh 2>/dev/null || systemctl reload sshd || true; fi
    rm -rf "$KEYS_DIR" "$CHROOT" /var/lib/dobby-keys "$OUTPUT"
    rmdir /etc/dobby/guests /etc/dobby 2>/dev/null || true
    if id "$USER_NAME" >/dev/null 2>&1; then
        pkill -KILL -u "$USER_NAME" 2>/dev/null || true  # an open SFTP session holds the user
        sleep 1
        userdel "$USER_NAME"
    fi
    echo "Uninstalled."
}

case "$ACTION" in
    install) install_all ;;
    uninstall) uninstall_all ;;
    *) echo "Usage: sh install.sh install --user NAME --key '<bot public key>' | uninstall --user NAME" >&2; exit 2 ;;
esac
