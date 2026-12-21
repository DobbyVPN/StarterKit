# Seller installation

Use a clean Linux VPS with Git, OpenSSH client, OpenSSL and Docker Compose. Monitoring additionally needs Python 3.11+, TUN and an approved Linux Dobby runtime. Run from the repository root.

## Install

1. Run `sh scripts/preflight.sh` and resolve missing dependencies. On a clean deployment run `sh install.sh`. Empty optional answers keep existing values on rerun. Enter the token at the hidden prompt. For automation supply the documented INSTALL variables via a private launcher. Set `INSTALL_NO_START=1` to prepare files only. This still creates real local keys.
2. With no SFTP host the bot can start without publishing users. Give the provider only `data/bot/sftp_key.pub`. The provider must manage existing users separately from this bot's complete replacement list. Ask for the host, port, user, verified public host key and HTTPS subscription URL template with {id}. Rerun the installer. Confirm list isolation before configuring SFTP.
3. Check `/start` with the owner and a test customer. Run `sh scripts/doctor.sh` after two minutes. Exit 2 means incomplete readiness, including no recorded successful export. A fresh empty database may have nothing to export. The checks cover container state, HTTP, database, Redis, worker activity, export history and monitor summary freshness. Confirm Telegram delivery and connectivity separately.
