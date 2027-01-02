# Preparing a StarterKit release

1. Choose a patch version for fixes, a minor version for compatible features or a major version for incompatible changes. Edit the runtime version in `bot/src/__version__.py`. The upstream package metadata stays separate.
2. Add the matching X.Y.Z heading first in [CHANGELOG.md](../CHANGELOG.md). Write the most important seller-facing changes in the first three short bullets. Include migration requirements and recovery instructions. Published entries stay in descending order.
3. Run `python3 -B scripts/test-release.py` and `python3 scripts/release.py --tag v0.4.0` with the proposed tag. The second command prints only the current notes. Run the offline suite and merge through a reviewed PR after CI passes.
4. Only with authorization, tag the reviewed main commit with the matching vX.Y.Z and push that tag. Protect release tags and limit creation to maintainers. Tag CI repeats the checks, verifies main ancestry and creates a draft. Never move a published tag.
5. Check the draft, target commit, migrations and rollback steps. Publish manually as the latest stable release only after approval. Drafts and prereleases do not trigger notices. The owner check uses the public latest release on GitHub and needs a publicly readable repository.

See [release notifications](admin.md#release-notifications) for timing, delivery limits and preferences.

## Recovery after migrations 0045 and 0046

Before upgrading a sales bot from 0.3.0, pause sales and grants, back up the database, queue state, configuration and current image, and check pending payments. PostgreSQL startup applies 0045 (key delay history) and 0046 (payments awaiting access). Do not downgrade with key delay records or outstanding fulfillment. Stop writers, reconcile operations since the backup and restore the matching pre-upgrade data, configuration and image together. For SQLite use the [two-file backup and recovery procedure](sqlite.md#recovery).

## Recovery after migration 0044

Migration 0044 blocks downgrades while trial promo codes or redemption records exist. If a rollback is necessary, stop the bot and worker and back up the current database. Restore the previous build with a compatible database backup. Reconcile any changes made since that backup before resuming service.
