# StarterKit

> **Экспериментальная ветка НПД.** Модуль по умолчанию выключен. При проверке запроса СМС получен HTTP 422. Авторизация и выдача чеков в рабочем кабинете не подтверждены. Не включайте автоматическую регистрацию доходов в рабочем магазине.


A Telegram bot and backend for selling VPN subscriptions on DobbyVPN.

- `bot/` — the bot, based on remnashop (MIT, see `bot/UPSTREAM.md`), with the Remnawave panel
  replaced by the DobbyVPN backend module in `bot/src/infrastructure/dobby/`.
- `docs/architecture.md` — how it fits together and what is not decided yet.
- `docs/remnawave-map.md` — every Remnawave call in remnashop and what replaced it.
- `docs/development.md` — build, tests, local run.

- [Optional NPD receipts](docs/npd.md) — experimental, off by default, for self-employed sellers serving individuals through YooKassa.

## Branding

The default menu works without a theme or Telegram Premium. The installer asks for a service name (or set `INSTALL_BRAND_NAME`). The client app name stays separate. See [customizing text and banners](docs/branding.md).

## Install

On a Linux server with Docker (any machine outside Russia, not the VPN server itself):

```sh
git clone https://github.com/DobbyVPN/StarterKit.git && cd StarterKit && sh install.sh
```

`install.sh` asks for:

- the bot token, service name, your Telegram ID and the support username;
- the YooKassa shop (optional, can be set later in the bot);
- the VPN server access from the team: SFTP host, port, user, host key and the link template (optional, can be added by running it again).

It generates the encryption key, the database password and the bot's SSH key for the VPN server, writes `bot/.env` (mode 600), and starts the bot. Running it again keeps the generated keys and passwords and offers the user names given before.

At the end it prints the bot's public key. Send it to the team that runs your VPN server: their Salt sets up the part that receives the key list, and they give you the SFTP host, port, user and host key to enter.

## License

The repository is licensed under Apache-2.0 (`LICENSE`). The code in `bot/` is a copy of
remnashop and stays under its MIT license (`bot/LICENSE`, source and commit in
`bot/UPSTREAM.md`).
