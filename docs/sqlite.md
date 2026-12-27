# Manual access on SQLite

This branch supports the administrator-managed deployment. Keep the original `snapshot/manual-access` branch and matching deployment backups for recovery. The PostgreSQL path remains available until an explicit cutover. The sales SQLite schema is incompatible with this branch.

## Prepare a separate copy

Use one bot per private local directory. Keep the sales installation, provider list, export history and credentials separate. Preserve the original application encryption key. Do not start a copy against the live provider or Telegram.

Use Python 3.12 in the locked bot environment from `bot/`. Set `DOBBY_ACCESS_MODE=manual`. Preserve the existing owner ID and policy. For a private installation set `DOBBY_OWNER_ONLY=1` and turn off access requests. Leave `STARTERKIT_RECEIPTS` unset. Keep `DATABASE_SQLITE_PATH` unset for import.

For a new installation with no existing users only, initialize both files in a private directory with mode 0700.

```sh
python -m src.infrastructure.database.sqlite_check --init /absolute/private/manual.sqlite
```

For existing installations, rehearse on dedicated copies of PostgreSQL revision 0046 and the matching Valkey/Redis state. Stop producers and scheduling. Drain pending work, allow in-flight jobs to finish and stop the worker. The old queue acknowledges delivery before completion. Confirm outstanding exports and notifications separately. Preserve the old image, settings and volumes.

```sh
python -m src.infrastructure.database.sqlite_transfer /absolute/private/manual.sqlite
python -m src.infrastructure.database.state_transfer /absolute/private/manual.sqlite
```

The import includes Telegram and offline accounts, access decisions, revision numbers, subscriptions, keys and expiration times. It checks every copied row, verifies grants through the SQLite ORM and refuses billing history. The second command requires no pending stream deliveries, active locks or unknown lag. It preserves expirations, held exports and monitoring approvals. Investigate missing state instead of initializing blank files.

Validate without starting the bot.

```sh
DATABASE_SQLITE_PATH=/absolute/private/manual.sqlite python -m src.infrastructure.database.sqlite_check
```

Compare account counts, pending requests, grants, revocations and the complete active key set with the stopped source before enabling exports. Verify that the provider list belongs exclusively to this bot. Never test with an empty replacement list. Repeat all checks on the final stopped source.

## Deployment and recovery

Keep `manual.sqlite` and `manual.sqlite.state` together under `data/bot` with mode 0600. Set `DATABASE_SQLITE_PATH=/opt/remnashop/data/manual.sqlite` in the protected bot environment. The directory must permit WAL, shared memory and instance lock files. Use Compose 2.24.4 or newer with `-f docker-compose.yml -f docker-compose.sqlite.yml` and, for monitoring, `-f monitoring/sqlite.example.yml`. Verify with `config --services`. Stop old containers explicitly. The bot runs its own scheduler and durable queue. No separate worker, database or receipt service is needed. The VPN probe remains separate.

After startup check `sh scripts/doctor.sh`, owner-only access, the original keys and monitoring. Investigate held queue entries without printing payloads or replaying broadcasts. Use SQLite backups of both files with writers stopped. Copying an open database may omit WAL changes. Before the first new write restore the previous image, configuration and matching volumes together if needed. After writes reconcile changed grants, expirations and provider state before rollback. No reverse migration is automatic.
