"""Deployment-level policy. Sales remain the default on existing installations."""

import os


def manual() -> bool:
    mode = os.getenv("DOBBY_ACCESS_MODE", "sales")
    if mode not in ("sales", "manual"):
        raise ValueError("Invalid DOBBY_ACCESS_MODE")
    return mode == "manual"


def owner_only() -> bool:
    if not manual():
        return False
    value = os.getenv("DOBBY_OWNER_ONLY", "0")
    if value not in ("0", "1"):
        raise ValueError("Invalid DOBBY_OWNER_ONLY")
    return value == "1"


def requests_enabled() -> bool:
    return manual() and not owner_only() and os.getenv("DOBBY_ACCESS_REQUESTS") == "1"


def require_manual() -> None:
    if not manual():
        raise PermissionError("The manual SQLite branch requires DOBBY_ACCESS_MODE=manual")
    owner_only()
    if os.getenv("STARTERKIT_RECEIPTS"):
        raise PermissionError("Receipt services must be disabled in manual mode")


def require_sales() -> None:
    if manual():
        raise PermissionError("This service grants access by administrator only")
