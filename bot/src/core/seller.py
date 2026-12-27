"""Reject legacy deployments before any commercial action."""

import os


def require_sales() -> None:
    if (
        os.getenv("DOBBY_ACCESS_MODE", "sales") != "sales"
        or os.getenv("DOBBY_OWNER_ONLY", "0") != "0"
        or os.getenv("DOBBY_ACCESS_REQUESTS", "0") != "0"
    ):
        raise PermissionError(
            "Unsupported access policy. Keep manual deployments on snapshot/manual-access."
        )
