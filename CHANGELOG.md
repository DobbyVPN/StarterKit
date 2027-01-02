# StarterKit

## 0.4.0

- Run a sales bot on one host with optional SQLite storage and built-in background jobs.
- See VPN check results, DNS diagnostics, incident history and server resource use in the bot.
- Track delayed keys and payments, customize subscription shortcuts and compare monthly receipts.

The admin dashboard and bot settings show the build commit alongside the release when available. Subscription reminders use shorter wording. Customers waiting for a key receive delay updates and an extra day after a qualifying delay.

**Upgrade** — This release targets sales bots. Keep manual-access bots on their existing branch. PostgreSQL remains the default. Back up data, settings, queue state and the previous image before upgrading. PostgreSQL migrations 0045 and 0046 record key delays and payments awaiting access. Switching to SQLite requires a separate rehearsal and transfer. Update the bot before updating an optional VPN probe.

**Recovery** — Stop writers and reconcile pending payments, key changes and receipts before restoring a matching backup and image. Downgrade guards protect key delay history and pending access. SQLite installations need both the sales and state files. Preserve the separate receipt ledger where applicable.

## 0.3.0

- Offer longer free trials with promo codes. New trials start when the customer taps the trial button.
- Ad link reports count issued trials and exclude test payments from buyer counts and revenue.
- The admin dashboard and bot settings show the installed StarterKit version even when the build tag is missing or outdated.
- Customers can open the terms and privacy policy with buttons. Only `/start` remains in the customer command menu.
- The bot retries startup after temporary Telegram errors and logs which step failed.

Back up the database before upgrading from 0.2.0. Trial promo codes require migration 0044.

## 0.2.0

- Customers with an active subscription can receive DobbyVPN release notifications and turn them off in the menu.
- The owner receives separate notifications about new StarterKit releases.
- This update requires migration 0043.

## 0.1.0

- Initial release with sales and manual access modes.
