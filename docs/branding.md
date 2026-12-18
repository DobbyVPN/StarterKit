# Branding a StarterKit installation

Set `BOT_BRAND_NAME` in the Compose env file to the service name. Default: VPN.
Set `BOT_APP_NAME` only if you distribute a compatible client. It defaults to DobbyVPN.
Changing the label does not change the download URLs, client compatibility, or the Telegram profile.
Configure the app links via the corresponding `DOBBY_DOWNLOAD_URL_*` settings.
Use BotFather to change the Telegram profile, description and avatar.

Use plain names of 1–36 letters, numbers, spaces or . _ + ( ) -.
For an unattended install set `INSTALL_BRAND_NAME`. An empty service name uses VPN.

## Menu style

The installer defaults to generated cards. Choose `cards` or `text` interactively, or set
`INSTALL_THEME` and `INSTALL_PALETTE` for unattended installs. For an existing installation
edit `BOT_THEME` and `BOT_PALETTE` in the Compose environment file, then recreate the bot,
worker and scheduler with the existing Compose project. No reinstall is needed.

- `cards` uses PNG photos above native Telegram buttons. Palettes are `graphite` (default),
  `forest` and `ocean`. Own section banners take precedence. Without fonts, the
  bot keeps the text and buttons. Container images include DejaVu Sans.
- `text` uses native messages and buttons without menu banners. This also applies
  to owner reports. Telegram profile images and files sent as documents are independent.
- For a custom theme keep the application name consistent with the real download links.

## Optional assets

In the supplied Compose setup place files under `data/assets/brand/` on the host.
No separate repository is required. Back up the directory before replacing files.
Do not place tokens, SSH keys, payment settings or customer data there.

- `ru/custom.ftl` can override individual Fluent messages. For a message with attributes or variants, copy the complete message including all branches before editing.
- `[[service]]` is the operator name. `[[app]]` is the client name.
- Theme translations take precedence over user translations and bundled translations.
- For optional PNG banners use `banners/none.png`, `active.png`, `expired.png`, `paused.png`, `admin.png`, `guide.png`, `download.png`, `connect.png`, `invite.png`, `users.png` under the same banners directory. The information and terms screens remain text-only for long documents. Existing custom dashboard, referral and owner menu banners still work. The previous bundled logo in persistent storage is ignored without deleting operator files. Enable `BOT_USE_BANNERS` to show the images.
- Telegram controls native button colors. HTML purchase widgets are opt-in via `DOBBY_PURCHASE_WIDGET=true` only for bots that support them.

Example override for `ru/custom.ftl`:

```ftl
msg-menu-how-it-works =
    <b>Как работает [[service]]?</b>
    Скопируйте ключ из бота и вставьте его в [[app]].
```

Recreate the bot, worker and scheduler using the existing Compose project after changing environment variables. Restart all three after editing only theme files. Check the welcome, active, expired, owner and client views on a test bot first.

## Storefront and tariffs

The owner can turn on **Витрина** under **Режим доступа** in the dashboard.
This opens registration to everyone and disables payments. Customers can review
available terms and totals. The preview button shows a notice without creating
a payment. Trials and promo activations are blocked. Check for pending invoices
before switching modes because payment processing also pauses. Turning the
storefront off leaves payments disabled and registration open. Review access,
trial availability and payment settings before going live.

The default editor supports multiple currencies. To use the simplified ruble
editor, place `{"currency":"RUB"}` in `tariffs.json` in the theme directory.
Set prices for each term. The displayed saving compares with the 30-day rate
and does not change the stored price.

Localized PNG files such as `banners/ru/welcome.png` and
`banners/ru/subscription.png` take precedence over generic section images.
For a text-only information screen add `information.html` in the theme directory.
An optional `terms.html` adds a link from that screen. Use Telegram HTML, up to
4096 UTF-16 code units per file. Only include text intended for customers.
