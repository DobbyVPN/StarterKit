# Seller installation

Use a clean Linux VPS with Git, OpenSSH client, OpenSSL and Docker Compose. Monitoring additionally needs Python 3.11+, TUN and an approved Linux Dobby runtime. Run from the repository root.

## Prepare the host

On a clean systemd VPS (Ubuntu 22.04/24.04 or Debian 12/13), copy the reviewed repository or install Git and clone it. Run from the checkout. The first command only inspects the host. Run the second as root after reviewing the plan.

```sh
sh scripts/bootstrap.sh --check
sudo sh scripts/bootstrap.sh --install
```

This installs host tools and, if absent, Docker Engine and Compose from Docker’s signed apt repository. It starts the new daemon. It does not configure a firewall or grant Docker privileges. Continue as a trusted Docker operator. Existing runtime conflicts require manual review. Monitoring needs Python 3.11+ even if the host ships an older version.

## Owner-managed access

For a separate VPN set without billing, select `manual` during installation. Sales remain the default on ordinary installs.

- New manual setups default to owner-only. Only the configured Telegram owner can use the bot in private. Other accounts cannot register or use buttons. For unattended setup set `INSTALL_MODE=manual` and `INSTALL_OWNER_ONLY=1`.
- Open **Добавить без Telegram** and send `/add Team A 01` with a unique, non-sensitive label. Pick 30 days, 90 days or unlimited access and confirm. For other periods use the reference on the card, for example `/grant m12 45`.
- Refresh the card after synchronization. Copy the verified link and deliver it privately. Treat it as a credential. Renewals preserve an active key. Revocation takes effect after the provider applies the next list. Check for a held export before assuming access has ended.
- Optionally choose `INSTALL_OWNER_ONLY=0` for customer access. Requests are separately opt-in with `INSTALL_REQUESTS=1`. Returning to owner-only does not revoke existing subscriptions.
- Keep existing accounts on a separate provider-managed list. Confirm isolation with the provider before setting `INSTALL_ISOLATED_LIST=yes`. The bot replaces its own list in full. No access to Salt is required on the bot host.

Skip the first plan, payment and checkout steps below in manual mode.

## Install

1. Run `sh scripts/preflight.sh fresh` on a new host. Stop if existing data or containers are found. Run `sh install.sh`. Enter the token at the hidden prompt. For automation, pass `INSTALL_BOT_TOKEN`, `INSTALL_OWNER_ID`, and `INSTALL_SUPPORT_USERNAME` via a private launcher. Optional integration variables are listed in install.sh. `INSTALL_NO_START=1` prepares files and keys only.
2. On first setup, enter days (1–3650) and whole RUB (1–99999999), or omit both. Automation uses `INSTALL_PLAN_DAYS` and `INSTALL_PLAN_RUB`. This creates one public VPN plan without traffic or device limits on the first database startup. Confirm the provider supports those terms. Edit or create plans in the bot afterwards. Restarting never restores a deleted plan.
3. You can skip SFTP and YooKassa. Give the provider only `data/bot/sftp_key.pub`. Ask for a dedicated replacement list isolated from existing accounts, host, port, user, verified public host key and HTTPS subscription URL template with {id}. Rerun the installer only after confirming list isolation. Manage existing payment credentials in the bot.

## Launch checklist

- Check `/start` with the owner and an authorized customer. Verify support, branding and prices. Under **Тарифы и промокоды** add a public active plan with a duration and price if skipped. Preview allows registration and browsing while blocking payments and trials.
- After two minutes run `sh scripts/doctor.sh`. Exit 1 indicates an error. Exit 2 lists incomplete steps, including intentional preview or no recent export. A fresh database may have nothing to export. Never send an empty replacement list as a test.
- Verify provider delivery and expiry with an authorized account. Confirm other users are preserved. Check the gateway mode and receipt requirements separately. Use isolated test credentials for checkout tests. Enable optional monitoring only after confirming inventory.
- Get owner approval before any launch. In `/access`, disable preview first (configured trials can then become available), then separately enable payments. Run the doctor again. Exit 0 confirms local checks only. It cannot certify Telegram delivery, real billing, tax receipts or a working VPN connection.

## Small VPS

Docker supervises one worker in both modes. Keep the default separate scheduler for independent restarts. To save memory on a single-worker VPS, set `STARTERKIT_SCHEDULERS=0` in the project root `.env`. Use `1` to switch back. Recreate both services with the same Compose files and overlays as the installation. Allow two minutes for the worker heartbeat, then run `sh scripts/doctor.sh`.

When scheduling runs inside the worker, stopping it also pauses scheduling. Missed intervals are not replayed. Valkey suppresses duplicate publication per periodic job per UTC minute. Keep payment and receipt safeguards in place for retries and interrupted work.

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

If Telegram upgrades a private group to a supergroup, the worker checks for a new ID every ten minutes and privately alerts the bot owner at most once a day. Verify the ID and DM the bot `/monitor_on NEW_ID`. Only the Telegram-reported successor is accepted. The owner must administer the private, non-forum supergroup and the bot must be able to post. No alerts go there until confirmation. Redis stores the approval separately from the original route file. Confirm again if Redis is reset.

## Customer statistics and administrator alerts

In **Статистика**, the new customer section follows people who registered during the selected calendar period in the seller’s time zone. Staff and manually provisioned accounts are excluded. Each person counts once per step. A customer can pay without taking a trial. Paid renewals also count toward paying customers. Only completed positive RUB payments count, excluding tests and refunds. Older trials already overwritten by purchases cannot be reconstructed.

**Настройки → Уведомления** controls registration, trial, purchase and renewal, promo code and bot lifecycle alerts for all administrators and configured notification chats. Changes also apply to the advanced notification menu. Customer messages, receipts and monitoring are independent.

### Optional provider confirmations

Configuration and connection rows appear only with confirmed events in the selected cohort. A download button, a readiness probe or a missing signal proves nothing about installation. StarterKit does not collect these events from VPN nodes by default.

A trusted local integration can pipe newline-delimited JSON into
`docker compose exec -T remnashop python -m src.infrastructure.dobby.milestones`.
Each object must contain exactly three fields.

- `login_hash` is the lower-case SHA-256 hex digest of the exported login (32 lower-case hex characters without hyphens, UTF-8).
- `event` is `configured` for a confirmed application configuration load or `connected` for a successful authenticated tunnel.
- `at` is the event time in ISO 8601 with a time zone.

Use only verified provider data for this seller. Never include a key, IP address or browsing history. The digest is pseudonymous. Do not log the input. Import a finished batch, then close stdin. Invalid input rolls back the batch. Replays keep only the earliest timestamp per customer and event.

## Release notifications

Apply migration 0043 before starting the updated bot, scheduler and worker. Checks use the public GitHub API without sending customer details. A private repository, a network outage or a rate limit can prevent notifications. A successful response must identify an official, published, stable release with a vX.Y.Z tag.

**DobbyVPN clients.** In sales mode with the default DobbyVPN repository, the first check silently records the current version. The worker checks GitHub every six hours at 03:00, 09:00, 15:00 and 21:00 Moscow time. A newer release supersedes any pending older one. Only unblocked customers with an active current subscription already in place at publication qualify. No device or installed version is collected. The message offers known release installers and the iOS App Store. A release without any recognized installer is skipped. Customers can disable these messages directly or switch them back on under **Информация → Обновления приложения**. They start enabled.

**StarterKit owner.** Once a day at 09:17 Moscow time, the worker checks for a newer version than the running bot. Only the configured owner with an owner account in the bot receives the notice. In sales mode use **Уведомления → Версии StarterKit**. In manual mode use **Уведомления о версиях StarterKit** under /start. The switch is independent of payment and customer alerts. No software is installed automatically.

Both types of release notices are sent only between 10:00 inclusive and 22:00 exclusive Moscow time (UTC+3). Every ten minutes during this window, the worker reads saved release details from PostgreSQL and can notify the owner and up to 40 customers. A delayed batch checks the time before each send. Remaining recipients wait until the next window. These hours apply only to release notices.

The database stores each recipient's preference and highest reserved version. To avoid duplicates, a crash or an ambiguous delivery timeout after reservation can result in a missed message. An explicit Telegram rate limit releases the reservation for a later pass. Downgrading the schema to 0042 deletes both notification tables, including opt-outs. Preserve them in backups.

For an upgrade, review the [changelog](../CHANGELOG.md) and release notes, back up configuration, database and current images, and verify recovery before applying migrations. Follow the launch checklist after restarting. Check private owner messages and the customer toggle before announcing availability.

## Diagnosing Telegram startup

Look for entries such as `WARNING | src.startup.commands:… | TelegramNetworkError` in the bot logs. The stage and exception class are recorded without request bodies, chat identifiers, tokens or exception messages. A warning means the bot is waiting to retry. An error marks a failed startup. Check the first startup error before the generic Uvicorn messages.

During startup, temporary network failures, timeouts and Telegram server errors allow three retries after 2, 5 and 10 seconds. A Telegram rate limit can extend the wait. Only the failed request is retried. This covers bot information, command menus, webhook information and webhook changes that preserve pending updates. Notification delivery and payments are outside this policy. Invalid credentials and bad requests do not trigger retries.

In polling mode, startup must remove the webhook with pending updates preserved before the bot reports readiness. If Telegram stays unreachable, the process exits and the container restart policy applies. Check the next startup and HTTP health before intervening.

## Customer documents

For sales, prepare your own UTF-8 files `terms.html` and `privacy.html` outside Git. Use plain text, balanced b, i, u, s, code, pre tags and links with HTTPS or mailto. Escape ampersands as `&amp;`. Maximum 4096 UTF-16 units per file including markup. Use Python 3.11+.

```sh
INSTALL_DOCUMENTS_DIR=/private/seller-docs INSTALL_REQUIRE_DOCUMENTS=1 sh install.sh
sh scripts/doctor.sh
```

The installer validates both files before replacing the pair in `data/assets/brand`. Omit the source on reruns to preserve installed files. Preview without documents gives a warning. Strict setup and the sales readiness check require both. This does not switch off existing sales. Restart the bot after manual edits. Check the terms and privacy buttons in Information and both checkout flows in private. If using a custom BOT_THEME_DIR, put both files there as well. If the registration rules gate is enabled, verify its separate external URL.
