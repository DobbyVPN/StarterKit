"""Optional, operator-supplied public Telegram HTML. Drafts are never loaded."""

from pathlib import Path

from src.core.branding import ROOT


def public_text(path: Path) -> str:
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8").strip()
    if not text or len(text.encode("utf-16-le")) > 8192:
        raise ValueError(f"Invalid public information length: {path.name}")
    return text


INFORMATION = public_text(ROOT / "information.html")
TERMS = public_text(ROOT / "terms.html")
PRIVACY = public_text(ROOT / "privacy.html")
