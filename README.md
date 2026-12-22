# StarterKit

A Telegram bot for selling DobbyVPN subscriptions. Use a separate bot for each VPN server group.

## Seller quick start

Choose sales or owner-approved access during setup. In manual mode the owner can issue keys to people without Telegram. By default only the owner can use a new manual bot. See the [installation and diagnostics guide](docs/seller.md) or [agent instructions](AGENTS.md).

| What you need | How to prepare |
|---|---|
| VPN server | Ask the VPN team for the SFTP connection details, SSH host key and subscription URL template. |
| Bot server | Use a separate Linux VPS outside Russia with Docker and Docker Compose. The bot, background workers and databases can share this server. |
| Telegram bot | Create a bot with [@BotFather](https://t.me/BotFather). Have your bot token, Telegram user ID, service name and support contact ready. |

On a fresh Ubuntu or Debian VPS, follow [host preparation](docs/seller.md#prepare-the-host) first. With Git, Docker and Compose ready, run from a private directory on the bot host.

```sh
git clone https://github.com/DobbyVPN/StarterKit.git && cd StarterKit && sh install.sh
```

1. Enter the bot credentials. Give the VPN team only the public key at `data/bot/sftp_key.pub`.
2. **Manual mode** — skip pricing and checkout. Follow [owner-managed access](docs/seller.md#owner-managed-access) to issue keys.
3. **Sales mode** — set the first plan in days and whole RUB, or add it later in the admin menu. New installations start in preview with payments and trials blocked. Reinstalling preserves existing settings. Complete the [launch checklist](docs/seller.md#launch-checklist) before opening sales.

Keep `bot/.env`, private keys and subscription links private. You can [customize the bot](docs/branding.md) without Telegram Premium.

Before sales, configure [customer documents](docs/seller.md#customer-documents).

## Monitoring

Monitoring is off by default. The [guided setup](docs/seller.md#optional-monitoring) discovers profiles and checks each exit twice before approval. A single Linux container with TUN access can [check all profiles in a subscription one at a time](monitoring/README.md#последовательная-проверка). Run it outside the VPN you are checking. Use the bot server if it has enough resources, or a separate server to keep checks independent of the bot's workload.

1. Prepare a dedicated subscription, the expected exit IP for each profile and an independent HTTPS endpoint that returns the caller's IP address.
2. Add the bot to a private Telegram group. [Configure the container, alert destination and report processing](monitoring/README.md).
3. Send `/monitor_on <chat_id>` in a private chat with the bot. For a group with topics, add the topic ID as the second argument. Verify that both failure and recovery alerts arrive. Use `/monitor_off` to stop notifications.

## Receipts for self-employed sellers

The [NPD module](docs/npd.md) is off by default. It supports one YooKassa shop receiving RUB payments from individuals.

The owner signs in to My Tax manually. Firefox starts on demand and closes after 60 seconds of inactivity. [Check available memory](receipts/README.md#запас-оперативной-памяти) and [test the setup](receipts/README.md#проверка-на-mac) before enabling automatic receipts.

## Owner shortcuts

In a private chat, use `/status` for daily sales and service status, `/access` for storefront and payment settings, and `/monitor` or `/receipts` for enabled modules. Monitoring snapshots expire after three minutes.

## Development

StarterKit is based on remnashop. The DobbyVPN integration in `bot/src/infrastructure/dobby/` replaces the Remnawave panel.

- [Architecture](docs/architecture.md)
- [Remnawave migration map](docs/remnawave-map.md)
- [Build and test instructions](docs/development.md)

## License

StarterKit is licensed under [Apache-2.0](LICENSE). The remnashop code in `bot/` retains its [MIT license](bot/LICENSE). See [UPSTREAM.md](bot/UPSTREAM.md) for the source and commit.

See [release notifications](docs/seller.md#release-notifications), the [changelog](CHANGELOG.md) and [release process](docs/releasing.md).
