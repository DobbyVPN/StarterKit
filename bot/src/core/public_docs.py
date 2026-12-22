"""Validate the two operator documents without importing the bot or its credentials."""

import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


def validate(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
        raise ValueError(path.name)
    raw = path.read_bytes()
    text = raw.decode("utf-8").strip()
    if "{{" in text or "<!" in text or "<?" in text or len(text.encode("utf-16-le")) > 8192:
        raise ValueError(path.name)
    try:
        root = ET.fromstring(f"<doc>{text}</doc>")
    except ET.ParseError as exc:
        raise ValueError(path.name) from exc
    if not "".join(root.itertext()).strip():
        raise ValueError(path.name)
    for node in root.iter():
        if node is root:
            continue
        if node.tag == "a" and set(node.attrib) == {"href"}:
            if node.attrib["href"].startswith(("https://", "mailto:")):
                continue
        if node.tag not in {"b", "i", "u", "s", "code", "pre"} or node.attrib:
            raise ValueError(path.name)
    return raw


def install(source: Path, dest: Path) -> None:
    docs = {
        name: validate(source / name)
        for name in ("terms.html", "privacy.html")
        if (source / name).exists() or (source / name).is_symlink()
    }
    if not docs or source.resolve() == dest.resolve():
        return
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        for name, raw in docs.items():
            (Path(tmp) / name).write_bytes(raw)
        for name in docs:
            os.replace(Path(tmp) / name, dest / name)


if __name__ == "__main__":
    try:
        install(Path(sys.argv[1]), Path(sys.argv[2]))
    except (ValueError, ET.ParseError, OSError):
        sys.exit("Check terms.html and privacy.html (UTF-8, Telegram HTML, 4096 units)")
