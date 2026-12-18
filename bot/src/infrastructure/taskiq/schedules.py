"""Single source of cron and retry labels for producers and consumers."""

import os
from typing import NotRequired, TypedDict


class Labels(TypedDict):
    schedule: list[dict[str, str]]
    retry_on_error: NotRequired[bool]


class MonitorLabels(TypedDict):
    schedule: NotRequired[list[dict[str, str]]]
    retry_on_error: bool


PERIODIC: dict[str, Labels] = {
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

if os.getenv("DOBBY_MONITOR_ENABLED") == "1":
    PERIODIC["dobby_monitor:monitor_task"] = {
        "schedule": [{"cron": "* * * * *"}],
        "retry_on_error": False,
    }

MONITOR_LABELS: MonitorLabels = {"retry_on_error": False}
if "dobby_monitor:monitor_task" in PERIODIC:
    MONITOR_LABELS["schedule"] = PERIODIC["dobby_monitor:monitor_task"]["schedule"]
