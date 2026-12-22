# StarterKit

Run a Telegram bot for each DobbyVPN server group. Choose **sales** for customer checkout or **manual** to issue keys yourself, including to people without Telegram.

**[Install v0.3.0](docs/admin.md#prepare-the-host)** · **[Update an existing bot](docs/admin.md#update-starterkit)** · [Changelog](CHANGELOG.md)

## Admin quick start

1. Prepare a separate Linux VPS, a [BotFather](https://t.me/BotFather) token, your numeric Telegram ID, service name and support username. Check data residency requirements before choosing a region.
2. [Generate the configuration](docs/admin.md#install). Send the VPN team only `data/bot/sftp_key.pub` and [confirm a dedicated account list](docs/admin.md#connect-the-provider).
3. [Check the installation](docs/admin.md#launch-checklist). Sales mode starts in preview. Manual mode defaults to owner-only access.

## Owner shortcuts

In private chat, use `/status` for sales and service status and `/access` for preview and payments. See [configuration files](docs/admin.md#configuration-files), [branding](docs/branding.md), [customer documents](docs/admin.md#customer-documents) and [campaigns](docs/admin.md#campaigns-and-trial-codes).

## Monitoring

[Optional VPN checks](docs/admin.md#optional-monitoring) require a dedicated subscription and a private Telegram group. Use `/monitor` for status. [Probe details](monitoring/README.md).

## Receipts for self-employed sellers

[Optional NPD receipts](docs/npd.md) support one YooKassa shop receiving RUB payments from individuals. Use `/receipts` for status.

## Development

StarterKit is based on remnashop. The DobbyVPN integration in `bot/src/infrastructure/dobby/` replaces the Remnawave panel.

- [Agent instructions](AGENTS.md)
- [Release process](docs/releasing.md)
- [Architecture](docs/architecture.md)
- [Remnawave migration map](docs/remnawave-map.md)
- [Build and test instructions](docs/development.md)

## License

StarterKit is licensed under [Apache-2.0](LICENSE). The remnashop code in `bot/` retains its [MIT license](bot/LICENSE). See [UPSTREAM.md](bot/UPSTREAM.md) for the source and commit.
