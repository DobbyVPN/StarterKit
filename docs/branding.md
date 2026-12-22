# Branding

Set these values in [`bot/.env`](admin.md#configuration-files). Recreate the bot, worker and scheduler with the existing Compose project after environment changes. For theme files alone, restart them.

| Setting | Default | Use |
|---|---|---|
| `BOT_BRAND_NAME` | `VPN` | Service name, 1–36 letters, numbers, spaces or `. _ + ( ) -` |
| `BOT_APP_NAME` | `DobbyVPN` | Compatible app label. Configure actual links with `DOBBY_DOWNLOAD_URL_*`. |
| `BOT_THEME` | `cards` | Generated cards or `text` for native messages and buttons |
| `BOT_PALETTE` | `graphite` | Card colors, also `forest` or `ocean` |

For unattended setup use `INSTALL_BRAND_NAME`, `INSTALL_THEME` and `INSTALL_PALETTE`. Change the Telegram profile and avatar through BotFather.

## Optional assets

Place customer-facing files in `data/assets/brand/`. Keep credentials and customer records elsewhere.

- `ru/custom.ftl` overrides bundled messages. Copy all variants of each overridden message. Use `[[service]]` and `[[app]]` for names.
- With `BOT_USE_BANNERS` enabled, custom PNG banners override generated images. Localized files such as `banners/ru/welcome.png` take precedence over generic files.
- `information.html` supplies the information screen. See [customer documents](admin.md#customer-documents) for terms and privacy.
- Enable `DOBBY_PURCHASE_WIDGET=true` only for bots supporting HTML purchase widgets.

## Storefront and tariffs

**Access mode → Storefront** opens registration and pauses payments, trials and promo activation. Check pending invoices before switching. Leaving preview keeps registration open and payments disabled. Follow the [sales checklist](admin.md#sales).

For a simplified ruble editor, save `{"currency":"RUB"}` in `tariffs.json` in the theme directory. The default editor supports multiple currencies. Savings compare each term with the 30-day rate.
