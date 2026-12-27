# StarterKit admin guide

[Install](#prepare-the-host) · [Check launch](#launch-checklist) · [Update](#update-starterkit) · [Campaigns](#campaigns-and-trial-codes) · [Monitoring](#optional-monitoring)

Use a separate bot, database and provider list for each VPN group. Menu labels here are English translations of the default Russian interface.

For the manual-access branch follow the [SQLite rehearsal and recovery guide](sqlite.md). The legacy PostgreSQL setup below remains available for existing deployments.

## Prepare the host

On a clean Ubuntu 22.04/24.04 or Debian 12/13 VPS with systemd and Git, clone the release once. Run subsequent commands from this directory.

```sh
git clone --branch v0.3.0 --single-branch https://github.com/DobbyVPN/StarterKit.git
cd StarterKit
sh scripts/bootstrap.sh --check
```

If dependencies are missing, review the check output before running `sudo sh scripts/bootstrap.sh --install`. This installs host tools and, if absent, Docker Engine and Compose. Configure firewall and Docker access separately.

## Install

Stop if you find existing seller files, containers or volumes. For a new installation, run the preflight check before generating files without starting services.

```sh
sh scripts/preflight.sh fresh && INSTALL_NO_START=1 sh install.sh
```

Enter the BotFather token at the hidden prompt, service name, menu style, numeric owner ID and support username without `@`. Leave the SFTP host blank for now.

| Mode | First setup |
|---|---|
| `sales` | Enter days (1–3650) and whole RUB (1–99999999) or skip both. The first public plan has no device or traffic limits. Leave the shop ID blank to configure YooKassa later. |
| `manual` | Keep owner-only access for private grants. No plan or checkout is required. |

For unattended setup pass the [installer inputs](../install.sh) through a private launcher. Keep tokens, configuration files and subscription links private.

## Connect the provider

Send **only `data/bot/sftp_key.pub`** to the VPN team. Keep `data/bot/sftp_key` private. Ask for the following.

- A restricted SFTP account that can upload `users.sls.tmp` and rename it to `users.sls`.
- Host, port, username and verified server public key (key type and base64 value without a comment).
- An HTTPS subscription URL template containing the literal placeholder `{id}`.

**Confirm list isolation before enabling SFTP.** Each upload replaces this bot’s entire list. Omitted accounts can lose access. Never test with an empty list. Only manual mode prompts for confirmation, but both modes require isolation.

Run `sh install.sh` from the same directory without `INSTALL_NO_START`. Confirm the rewrite, retain the token and mode, then enter the provider details. The installer starts the bot and waits for HTTP readiness before starting background services.

## Configuration files

| Path | Purpose |
|---|---|
| `bot/.env` | Credentials, owner, mode, delivery and [branding](branding.md) |
| `.env` | Optional Compose settings such as [scheduler count](#small-vps) |
| `data/assets/brand/` | Theme and [customer documents](#customer-documents) |
| `data/bot/` | Persistent delivery keys and bot state |

Recreate affected services with the original Compose project and overrides after changing environment files.

## Launch checklist

Wait two minutes, then run `sh scripts/doctor.sh`.

| Exit | Next step |
|---|---|
| 1 | Resolve the reported error. See [startup diagnostics](#diagnosing-telegram-startup). |
| 2 | Check each warning. Preview, disabled payments or no first export may be expected. Resolve missing provider settings or held exports before granting access. |
| 0 | Local checks passed. Verify Telegram and VPN access separately. |

Send `/start` as the owner. Follow the checklist for your mode. Use an authorized account to verify delivery, connection, expiry and renewal. Test revocation only on a designated test account. Confirm unrelated provider accounts remain intact.

## Owner-managed access

1. In owner-only mode verify that another account cannot register or use controls.
2. Choose **Add without Telegram**, send `/add Team A 01` with a unique, non-sensitive label, choose a term and confirm. For other periods use the card reference, for example `/grant m12 45`.
3. Refresh the card after synchronization and share the verified link privately. Renewals preserve active keys. Revocation takes effect when the provider applies the next list.

To allow customers, set `INSTALL_OWNER_ONLY=0` during setup. Requests require `INSTALL_REQUESTS=1`. Switching back to owner-only preserves existing subscriptions.

## Sales

1. Check preview with an authorized customer. Review support, prices and documents. Add any missing public plan under **Plans and promo codes → Plans**.
2. Verify gateway mode and [receipt requirements](npd.md). Use isolated test credentials for checkout tests.
3. With owner approval, disable preview in `/access`. Trials and promo activation can become available immediately. Enable payments separately and rerun the doctor.

## Update StarterKit

For a standard installation, run these steps in the existing checkout. With custom images, monitoring or receipt overlays, adapt the commands to preserve the original project, files and mounts.

**Before updating, back up the database, configuration, persistent data and current image.** Review the [changelog](../CHANGELOG.md), resolve local changes and pause sales and grants. The example targets v0.3.0.

```sh
git fetch origin tag v0.3.0 &&
git switch --detach v0.3.0 &&
docker compose config -q &&
docker compose build remnashop &&
docker compose stop remnashop-taskiq-worker remnashop-taskiq-scheduler &&
docker compose up -d --no-deps --no-build remnashop
```

The bot runs migrations on startup. Wait up to three minutes for a healthy response and verify schema `0046`.

```sh
docker compose exec -T remnashop python -c 'import os, urllib.request; print(urllib.request.urlopen("http://127.0.0.1:" + os.getenv("APP_PORT", "5000") + "/health", timeout=4).read().decode())'
docker compose exec -T remnashop-db psql -U remnashop -d remnashop -Atc 'SELECT version_num FROM alembic_version'
```

If either check fails, keep background services stopped and review [recovery](releasing.md#recovery-after-migration-0044). Once both pass, start the background services.

```sh
docker compose up -d --no-deps --no-build remnashop-taskiq-worker remnashop-taskiq-scheduler
```

Repeat the [launch checks](#launch-checklist) before resuming operations. In sales mode verify the version under **Settings → Bot settings**.

## Subscription duration buttons

Open a user's current subscription and select **Change expiry**. A shortcut immediately
adds or subtracts days. You can also send a signed day count manually. Check prior grants
before applying a review bonus, as shortcuts can be used repeatedly.

Owners and developers can select **Настроить кнопки** to edit the shared list.
Select a button to move, remove or replace it, or add one by sending a signed number
and an optional caption, for example `+9 за отзыв`. Use up to 24 buttons with captions
of up to 32 characters. **Сохранить** applies the draft to all user cards without
changing any subscription. **Отмена** discards it. Restoring defaults also requires saving.

## Campaigns and trial codes

Create one active link per placement under **Settings → Bot settings → Advertising**. Copy the generated URL. Only registration through the link sets the source. Select the saved link and open **Statistics** to check results.

For a three-day free trial, choose **Plans and promo codes → Promo codes → Create promo code → Trial subscription**. Enter `14` for the total days and check eligibility, usage limits and expiry.

| New customer action | Expected result |
|---|---|
| Register through the link | One registration. The button still shows three days. |
| Confirm the code with preview off | The button shows 14 days. The trial has not started. |
| Tap the free trial button | One trial. The countdown starts. |

An eligible active trial extends to 14 days from its original start. Bonuses cannot stack or replace paid access. Test payments do not count. A completed positive non-test payment counts the buyer once. Renewals contribute to revenue.

## Customer documents

Supply either or both UTF-8 files `terms.html` and `privacy.html` outside Git. Each supports up to 4096 UTF-16 units including markup. Use balanced `b`, `i`, `u`, `s`, `code`, `pre` tags and HTTPS or mailto links. Escape ampersands as `&amp;`.

With Python 3.11+, run `INSTALL_DOCUMENTS_DIR=/private/seller-docs sh install.sh` using your directory. Omitted files retain previous versions. Installed documents appear in Information and checkout. For a custom `BOT_THEME_DIR`, place the files there too. Restart after manual edits.

## Small VPS

Set `STARTERKIT_SCHEDULERS=0` in the root `.env` to schedule tasks inside the single worker. Use `1` for the separate scheduler. Recreate both services and run the doctor after two minutes. Embedded scheduling pauses with the worker. Missed intervals are not replayed.

## Release notifications

All times are Moscow time. Delivery runs every ten minutes from 10:00 until 22:00, excluding 22:00. Updates install manually.

- **Customers** — In sales mode the worker checks DobbyVPN at 03:00, 09:00, 15:00 and 21:00. The first check is silent. Eligible active subscribers can opt out under **Information → App updates**.
- **Owner** — The worker checks for newer StarterKit releases at 09:17 daily. Use **Notifications → StarterKit releases** in sales mode or **StarterKit release notifications** under `/start` in manual mode.

## Diagnosing Telegram startup

Check the first startup error in the bot logs privately. Temporary Telegram errors retry after 2, 5 and 10 seconds. Rate limits can extend the wait. Invalid credentials require correction. In polling mode, webhook removal must succeed before HTTP readiness.

## Customer statistics and administrator alerts

**Statistics** counts each new customer once per step for the selected registration period in the configured time zone. Staff and manual accounts are excluded. Customers can pay without taking a trial. Only completed positive RUB payments count, excluding tests and refunds.

**Settings → Notifications** controls registration, trial, payment, promo and bot lifecycle alerts for administrators and notification chats. Customer, receipt and monitoring alerts are independent.

### Optional provider confirmations

Configuration and connection rows appear only with confirmed events in the selected cohort. A download button, a readiness probe or a missing signal proves nothing about installation. StarterKit does not collect these events from VPN nodes by default.

A trusted local integration can pipe newline-delimited JSON into
`docker compose exec -T remnashop python -m src.infrastructure.dobby.milestones`.
Each object must contain exactly three fields.

- `login_hash` is the lower-case SHA-256 hex digest of the exported login (32 lower-case hex characters without hyphens, UTF-8).
- `event` is `configured` for a confirmed application configuration load or `connected` for a successful authenticated tunnel.
- `at` is the event time in ISO 8601 with a time zone.

Use only verified provider data for this seller. Never include a key, IP address or browsing history. The digest is pseudonymous. Do not log the input. Import a finished batch, then close stdin. Invalid input rolls back the batch. Replays keep only the earliest timestamp per customer and event.

## Optional monitoring

Use Python 3.11+, Linux TUN and a dedicated subscription. Only use this setup on a fresh standard installation without custom Compose overrides. For other deployments see the [monitoring guide](../monitoring/README.md).

Build from an approved runtime containing only `dobbyvpn/bin/dobby-cli`, `dobbyvpn/bin/dobbyvpn-backend` and their libraries in `dobbyvpn/lib`. Keep profiles and keys outside the build context.

```sh
docker build -t starterkit-base:local -f monitoring/base.Dockerfile /path/to/clean-runtime
mkdir -p data/monitor
chmod 700 data/monitor
```

Save the subscription as `data/monitor/service.toml` with mode 600. Add the bot to a private Telegram group. Set `CHAT` to the negative group ID, `DNS` to the resolver and `CONTROL` to an approved HTTPS endpoint returning the caller’s IP. It sees direct and VPN exit addresses. For forum groups add `--topic` and the topic ID to both commands.

```sh
python3 scripts/monitor.py --chat "$CHAT" --dns "$DNS" --control "$CONTROL"
```

Discovery connects twice per profile. Verify `data/monitor/candidate.json` against the provider’s expected exits. On approval, set `FINGERPRINT` to the printed value. Applying recreates the bot services and starts the probe.

```sh
python3 scripts/monitor.py --chat "$CHAT" --dns "$DNS" --control "$CONTROL" --apply "$FINGERPRINT"
```

Send `/monitor_on CHAT_ID` privately, adding the topic ID if needed. Verify alerts with `/monitor`. After a group migration, verify the Telegram-reported successor and confirm `/monitor_on NEW_ID` as a group admin. Repeat after a Redis reset. `/monitor_off` silences alerts. To stop the probe, use `docker stop` with its exact name from `docker ps`.

### Key delivery delays

Set `DOBBY_KEY_DELAY_COMPENSATION=true` on the worker to enable customer notices and compensation (off by default). From the first failed link check, the watcher warns after two minutes and promises an extra day after ten minutes if the key still isn't ready. At the first successful check after ten minutes, the worker extends the current finite subscription by 24 hours once, even if the check skipped the promise. The key message confirms the credit. Checks run periodically. Delivery does not require a Telegram read receipt.

Migration 0045 stores notice attempts and credits per subscription. Back up the database before upgrading. Keep this table on rollback to avoid duplicate credits.

### Operational alerts

After migration 0046 set `DOBBY_OPERATIONS_ALERTS=1` on **both** the polling/webhook bot and worker. The bot checks every 30 seconds. Only the configured owner receives operational details privately. Existing developer/admin stuck-link notices remain enabled. Disable on both processes to resume legacy owner notifications.

- One editable card covers failed exports (5 minutes) and waiting links (1 minute). Separate reminders at 15, 30 and 60 minutes and hourly thereafter. An empty queue does not prove receipt. Telegram acceptance is counted separately from unconfirmed sends.
- Missing scheduled export, link, reminder or payment checks for 150 seconds and missing polling responses for 120 seconds are reported by the bot process. The worker cannot report a total host outage. No external monitoring is configured.
- A newly confirmed real payment still awaiting application after 60 seconds is identified by internal transaction number. Check billing and subscription history before intervening. Applying the purchase clears the marker atomically with the subscription change. A refund also closes it. Never replay a payment based solely on a warning.
- Failed payment sweeps, key delay processing errors and unconfirmed notifications have separate alerts. Notification failures are grouped over five minutes. Owner delivery failures are retried. A Telegram timeout can leave delivery uncertain. Customer messages are not blindly resent.
- Redis holds incident and delivery counters. Keep it across restarts. Confirm no outstanding payments before downgrading the schema. Back up the database and preserve migration 0046 if reverting images.
