# SQLite sales storage

This opt-in path replaces the sales PostgreSQL database on one host. The bot, Taskiq worker and scheduler still use the same Redis instance. Receipt sessions and the NPD ledger remain separate. Existing installations keep PostgreSQL unless explicitly switched. Do not use this path for a manual deployment or a network filesystem.

## Offline rehearsal

Use a private working directory, Python 3.12 and the locked bot environment. Run the following from `bot/`. The source for an import must be a dedicated copy of a revision 0046 sales database. Use private environment settings and preserve the original application encryption key. Stop all writers before taking the snapshot. Do not use a rehearsal database for notifications, exports or checkout.

Choose one creation command. The first is for empty installations. The second reads the configured PostgreSQL database under a read-only repeatable-read transaction. Leave `DATABASE_SQLITE_PATH` unset for import.

```sh
python -m src.infrastructure.database.sqlite_check --init /absolute/private/fresh.sqlite
python -m src.infrastructure.database.sqlite_transfer /absolute/private/imported.sqlite
```

The importer refuses manual users, unexpected tables or columns and existing destinations. It checks every copied row, foreign keys and database integrity, and preserves sequence high-water marks. Keep enough space for the source, staged file, WAL and backup. A failed transfer must be repeated with a clean destination.

Validate the chosen file without launching the bot.

```sh
DATABASE_SQLITE_PATH=/absolute/private/imported.sqlite python -m src.infrastructure.database.sqlite_check
```

Compare user, subscription, payment, pending fulfillment, trial, key-delay and release history totals. Check the last confirmed export and pending receipt jobs separately. The sales database alone cannot restore the Redis queue, bot secrets or NPD ledger.

## Single-host configuration

Use Docker Compose 2.24.4 or newer. The existing `data/bot` mount is shared by the bot and worker. Keep the validated file in that private directory with mode 0600 and set `DATABASE_SQLITE_PATH=/opt/remnashop/data/sales.sqlite` in `bot/.env` if its name is `sales.sqlite`. Both processes must see the same file and have permission to create its WAL and shared-memory files. The entrypoint refuses to start on a missing file. Never create an empty file to recover a missing database.

The installer and doctor select `docker-compose.sqlite.yml` when this setting is present. For direct Compose commands include `-f docker-compose.yml -f docker-compose.sqlite.yml` and append any existing seller and monitoring overlays. The PostgreSQL service stays behind a separate profile. Retain the old volume. Before a live cutover, stop all old writers, reconcile in-flight payments, confirm a current backup and repeat the import. Keep exports and payments paused until the migrated data is verified.

## Recovery

Use the SQLite backup API for live snapshots. Copying the main file during writes can omit committed changes in the WAL. Keep backups private. Restore to a new name, validate, then switch all stopped processes together. Before the first SQLite write, rollback can restore the old configuration, image, PostgreSQL volume and matching queue state. After writes, first reconcile new payments, receipts, grants and key changes. Switching directly to stale PostgreSQL could duplicate charges or lose access. This tool performs no reverse migration.
