# Remnawave calls in remnashop

Every place where remnashop talks to the Remnawave panel, and what StarterKit does with it.
Upstream commit: see `bot/UPSTREAM.md`. Paths are relative to `bot/src/`.

remnashop reaches the panel in three ways:

1. The `Remnawave` protocol (`application/common/remnawave.py`), implemented by `RemnawaveImpl`
   (`infrastructure/services/remnawave.py`) on top of the `remnapy` SDK. StarterKit replaces the
   implementation with `DobbyBackend` (`infrastructure/dobby/backend.py`).
2. Direct `RemnawaveSDK` calls that bypass the protocol.
3. Webhooks from the panel. StarterKit removed the endpoint and its service.

## 1. `Remnawave` protocol

| Method | Called from | What remnashop does | What it reads back | Needed | DobbyBackend |
|---|---|---|---|---|---|
| `try_connection` | `lifespan.py` | Checks panel version at startup; on error sends an admin alert, bot keeps running | `Version` | No | Returns min supported version |
| `create_user` | `subscription/commands/purchase.py` (trial, new purchase), `subscription/commands/set_plan.py` (admin sets plan), `promocode/commands/activate.py` (promo gives a subscription) | Creates a panel user before the bot stores the subscription | `uuid`, `status`, `expire_at`, `subscription_url` → saved as `Subscription.user_remna_id`, `status`, `expire_at`, `url` | **Yes** | The user's permanent login (new UUID only for the first subscription), expiry from plan, link from template; triggers export |
| `update_user` | `purchase.py` (renew, change plan, trial → paid), `set_plan.py`, `promocode/.../activate.py` (days, traffic, devices), `subscription/commands/management.py` (admin: add days, traffic and device limits) | Pushes new expiry, limits and enabled/disabled status | `uuid`, `status`, `expire_at`, `subscription_url` | **Yes** | Echoes the data, keeps the UUID; triggers export |
| `enable_user` / `disable_user` | `management.py` `ToggleSubscriptionStatus` (admin) | Enables or disables access | — | **Yes** | Triggers export (disabled users are left out of the file) |
| `delete_user` | `management.py` `DeleteSubscription` (admin) | Deletes the panel user | `bool` | **Yes** | Triggers export |
| `get_user_by_uuid` | `user/queries/profile.py` (admin subscription screen; raises if `None`), `web/endpoints/public/subscription.py` (web cabinet) | Reads the panel's view of a subscription | `uuid`, `status`, `expire_at`, `subscription_url`, limits, `used_traffic_bytes`, `online_at`, `last_connected_node_uuid`, squads | Yes (admin screens) | Built from the bot database; traffic, node and squad fields empty |
| `get_users_by_telegram_id` | not called (the sync screens were removed) | — | — | No | From the bot database |
| `get_users_by_email` | not called | — | — | No | From the bot database |
| `get_all_users` | not called (the panel import was removed) | — | — | No | `[]` |
| `get_devices` | `user/queries/profile.py`, `telegram/routers/menu/getters.py` (user's "devices" screen), `web/.../subscription.py` | Lists HWID devices | `HwidDeviceDto` list | No | `[]` |
| `delete_device`, `delete_all_devices` | `remnawave/commands/management.py` (user resets devices) | Removes HWID devices | remaining count | No | No-op |
| `drop_connections` | same | Kicks live connections | — | No | No-op |
| `reset_traffic` | `remnawave/commands/management.py` (admin), `update_user(reset_traffic=True)` on purchase | Resets used traffic | — | No | No-op |
| `revoke_subscription` | `remnawave/commands/management.py` (user or admin "reissue link") | Rotates the subscription link | — | Later | Logs a warning; needs a link-rotation call in the config-delivery service |
| `get_squads_available`, `get_internal_squads`, `get_external_squads` | not called (the squads screens were removed) | — | — | No | `False` / `[]` |
| `apply_sync` | not called (the panel sync was removed) | — | — | No | Same field copy, local only |

## 2. Direct `RemnawaveSDK` calls

These still go to `REMNAWAVE_HOST` and fail without a panel. Each caller is listed with how it
behaves today.

| Call | File | Feature | Without a panel | Needed |
|---|---|---|---|---|
| `users.disable_user` / `users.enable_user` | `subscription/commands/management.py` `DisableTrialSubscription`, `EnableTrialSubscription` | Trial is paused when the user leaves a required channel | Fixed in StarterKit: goes through the `Remnawave` protocol, so `DobbyBackend` handles it | Yes |
| `nodes.get_one_node`, `external_squads.get_external_squad_by_uuid` | `user/queries/profile.py` | Admin subscription screen: last node, squad | Not called: the adapter returns no node or squad | No |

## 3. Webhooks from the panel

Removed in StarterKit (the endpoint and its service). For reference, what upstream did with them:

| Event | What remnashop does | Needed | Replacement |
|---|---|---|---|
| `user.expires_in_72/48/24_hours` | Renewal reminder to the user | **Yes** | Own scheduled task over `Subscription.expire_at` (not done yet) |
| `user.expired`, `user.expired_24_hours_ago` | "Subscription expired" message | **Yes** | Same scheduled task (not done yet) |
| `user.created`, `user.modified`, `user.deleted`, `user.enabled`, `user.disabled`, `user.revoked`, `user.limited` | Syncs panel changes back into the bot | No | The bot is the source of truth |
| `user.first_connected`, `user.not_connected` | Admin event; nudges a user who never connected | Later | Needs connection data from the config-delivery service |
| `user_hwid_devices.*` | Device added/removed notifications | No | — |
| `node.connection_lost/restored`, `node.traffic_notify` | Admin alerts about servers | Later | StarterKit's own server monitoring (see plan) |
| `torrent_blocker.report` | Torrent block notice | No | — |

## What remnashop expects back

- **A stable id per subscription** (`uuid`). It is stored in `subscriptions.user_remna_id` and
  used to find the subscription again. With a panel a new subscription after expiry or delete
  got a new id. `DobbyBackend` gives each user one id for life (the id of their first
  subscription) and exports it as the login.
- **`subscription_url`**, stored in `subscriptions.url` and shown behind the "Connect" button.
- **`expire_at`**: for a plan of N days the panel returned now + N days (0 days = year 2099,
  "unlimited"). Renewal computes the new date in the bot and sends it to the panel.
- **`status`**: `ACTIVE` or `DISABLED`.
- Errors: `update_user` raises if the user does not exist; `delete_user` returns `False`.
  `DobbyBackend` never raises for these because the bot database is authoritative.
