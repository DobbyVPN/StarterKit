# Seller installation

Use a clean Linux VPS with Git, OpenSSH client, OpenSSL and Docker Compose. Monitoring additionally needs Python 3.11+, TUN and an approved Linux Dobby runtime. Run from the repository root.

## Install

1. Run `sh scripts/preflight.sh` and resolve missing dependencies. On a clean deployment run `sh install.sh`. Empty optional answers keep existing values on rerun. Enter the token at the hidden prompt. For automation supply the documented INSTALL variables via a private launcher. Set `INSTALL_NO_START=1` to prepare files only. This still creates real local keys.
2. With no SFTP host the bot can start without publishing users. Give the provider only `data/bot/sftp_key.pub`. The provider must manage existing users separately from this bot's complete replacement list. Ask for the host, port, user, verified public host key and HTTPS subscription URL template with {id}. Rerun the installer. Confirm list isolation before configuring SFTP.
3. Check `/start` with the owner and a test customer. Run `sh scripts/doctor.sh` after two minutes. Exit 2 means incomplete readiness, including no recorded successful export. A fresh empty database may have nothing to export. The checks cover container state, HTTP, database, Redis, worker activity, export history and monitor summary freshness. Confirm Telegram delivery and connectivity separately.

## Optional monitoring

Use an approved local PROBE_BASE image with matching CLI and backend, or prepare one from the provider's trusted Linux package. The build directory must contain only dobbyvpn/bin/dobby-cli, dobbyvpn/bin/dobbyvpn-backend and corresponding libraries under dobbyvpn/lib. No profiles, keys or other data. The build needs package network access.

```sh
docker build -t starterkit-base:local -f monitoring/base.Dockerfile /path/to/clean-runtime
mkdir -p data/monitor
chmod 700 data/monitor
```

Have the operator provide a dedicated subscription as data/monitor/service.toml with mode 600. Use a private group with the bot added. Supply the actual negative chat ID, DNS and approved HTTPS IP responder. For forum groups also pass --topic with the topic ID. The responder sees the direct and VPN exit addresses.

```sh
python3 scripts/monitor.py --chat "$CHAT" --dns "$DNS" --control "$CONTROL"
```

This first command really connects twice per profile in an isolated container. It stops on unsupported or ambiguous profiles, unexpected cleanup or unstable addresses. Review data/monitor/candidate.json privately against the provider inventory. Two matching observations do not prove the expected exit. Use --base for a custom trusted local image. Keep the same arguments on both runs.

```sh
python3 scripts/monitor.py --chat "$CHAT" --dns "$DNS" --control "$CONTROL" --apply "$FINGERPRINT"
```

The second command recreates the three bot services with the monitoring overlay and starts the probe. Use only on a fresh standard installation without custom Compose overrides. The owner sends `/monitor_on CHAT_ID` in private, adding the topic ID if applicable. Confirm the startup notice, then check /monitor. /monitor_off stops notifications only. To stop the probe use `docker stop` with its exact container name from `docker ps`. Preserve the route and state for investigation. Inventory changes require review before replacing state.
