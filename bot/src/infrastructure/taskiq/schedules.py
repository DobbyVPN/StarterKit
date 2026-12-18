"""Single source of cron and retry labels for producers and consumers."""

from typing import Any

PERIODIC: dict[str, dict[str, Any]] = {
    "backup:auto_backup_task": {"schedule": [{"cron": "0 * * * *"}]},
    "blacklist:auto_blacklist_sync_task": {"schedule": [{"cron": "0 */6 * * *"}]},
    "broadcast:delete_broadcasts_task": {"schedule": [{"cron": "0 0 */7 * *"}]},
    "dobby_export:export_users_task": {
        "schedule": [{"cron": "* * * * *"}],
        "retry_on_error": False,
    },
    "dobby_links:watch_links_task": {"schedule": [{"cron": "* * * * *"}], "retry_on_error": False},
    "dobby_payments:sweep_pending_payments_task": {
        "schedule": [{"cron": "* * * * *"}],
        "retry_on_error": False,
    },
    "dobby_reminders:renewal_reminders_task": {
        "schedule": [{"cron": "* * * * *"}],
        "retry_on_error": False,
    },
    "npd:sync_receipts": {"schedule": [{"cron": "* * * * *"}], "retry_on_error": False},
    "payments:cancel_old_transactions_task": {"schedule": [{"cron": "*/30 * * * *"}]},
}
