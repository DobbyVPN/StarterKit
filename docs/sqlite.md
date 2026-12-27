# SQLite sales deployment

Set up one sales bot on one host with local storage. In this mode the bot schedules and executes Taskiq jobs itself. It needs no PostgreSQL, Redis/Valkey, Taskiq worker or scheduler service. The Python libraries remain for the existing task definitions, state interfaces and legacy deployments. Leaving `DATABASE_SQLITE_PATH` unset preserves the previous deployment model. Keep manual deployments on `snapshot/manual-access`.

## Prepare the files offline

Use Python 3.12 and the locked bot environment from `bot/`. Use a private local directory with mode 0700. Never put either file in Git or a build context. Network filesystems and multiple replicas are unsupported.

For a **new, empty installation only**, create both files together.

```sh
python -m src.infrastructure.database.sqlite_check --init /absolute/private/sales.sqlite
```

For **existing sales data**, first rehearse on dedicated copies of revision 0046 PostgreSQL and the same seller's Redis/Valkey database. Preserve the application encryption key. Stop producers and scheduling, drain user jobs and let active handlers finish before stopping the worker. The legacy worker acknowledges jobs at receipt, so an empty stream backlog alone cannot prove completion. Reconcile pending payments, broadcasts, access changes and receipts independently. Keep the old volumes, configuration and image for rollback. Never launch a rehearsal copy against Telegram, checkout or the provider.

Leave `DATABASE_SQLITE_PATH` unset for import. Use private source settings and unused absolute destinations.

```sh
python -m src.infrastructure.database.sqlite_transfer /absolute/private/sales.sqlite
python -m src.infrastructure.database.state_transfer /absolute/private/sales.sqlite
```

The first command reads a repeatable-read PostgreSQL snapshot and checks rows, references and sequence high-water marks. The second requires a quiescent state store. It checks consumer lag, pending deliveries and locks, then imports persistent state, expirations and periodic minute markers. It skips disposable caches and stale worker heartbeats. It does not replay the old stream. A missing export baseline for existing subscriptions blocks import. Investigate missing data before proceeding. Never initialize blank state for an existing deployment.

Validate without starting the bot.

```sh
DATABASE_SQLITE_PATH=/absolute/private/sales.sqlite python -m src.infrastructure.database.sqlite_check
```

Compare user, subscription, payment, pending fulfillment, trial, key-delay and release history totals. Check the last confirmed export, held exports, monitoring destination and receipt ledger separately. Repeat on the final stopped source before switching. Keep payments and exports paused until verified.

## Run one bot

Use Docker Compose 2.24.4 or newer. Keep both validated files under the existing private `data/bot` mount with mode 0600. The bot needs write access to the directory for WAL, shared memory and its instance lock. Set `DATABASE_SQLITE_PATH=/opt/remnashop/data/sales.sqlite` in `bot/.env`. The second file must be named `sales.sqlite.state`. Startup refuses missing files. Do not copy over open databases.

The installer and doctor select `docker-compose.sqlite.yml` for this setting. For direct Compose commands use `-f docker-compose.yml -f docker-compose.sqlite.yml`. Verify the effective configuration with `config --services`. Stop old containers explicitly before cutover. Changing profiles does not stop running containers. Keep the migration profile disabled.

- With monitoring enabled append `-f monitoring/sqlite.example.yml`. The separate VPN probe remains unchanged.
- For the isolated browser receipt setup append `-f receipts/server.yml -f receipts/sqlite.yml`. Use a compatible bot image containing this revision. The bot reconciles the NPD ledger. The protected browser, guard and separate ledger remain necessary. Keep submission disabled during rehearsal.
- Run `sh scripts/doctor.sh` after two minutes. Verify background activity, delivery and the approved monitoring route before opening sales.

## Recovery

The bot claims jobs durably, runs up to 16 concurrently and records each periodic enqueue and its UTC minute together. After a crash it retries interrupted work. An external action can succeed immediately before a crash, so handlers still need idempotency and reconciliation. Interrupted broadcasts and payment-restored notifications are held for manual review, as are unknown task names. Doctor reports held rows. Check their count privately with `SELECT count(*) FROM jobs WHERE running=2` in the state file. Do not print payloads or blindly resend. During bot downtime the scheduler also stops. Missed cron minutes are not replayed.

The existing sales dump alone is insufficient to restore the bot. Stop writers and use the SQLite backup API for **both** sales and state files, plus a matching separate NPD backup if enabled. A plain copy can omit committed WAL entries. Keep the provider list and protected configuration with the recovery plan. Restore to new names, validate both files and reconcile outstanding work before startup. Before the first SQLite write, rollback can restore the old configuration, image, PostgreSQL volume and matching queue state. After writes, first reconcile new payments, receipts, grants and key changes. There is no automatic reverse migration.
