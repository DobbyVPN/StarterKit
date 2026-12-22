"""Validate the runtime version and extract notes for a release draft."""

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"


def notes(source: str, changes: str, tag: str | None) -> str:
    versions = re.findall(r'^__version__ = "(' + VERSION + r')"$', source, re.M)
    if len(versions) != 1:
        raise ValueError("Expected one X.Y.Z runtime version")
    version = versions[0]
    if tag is not None and tag != "v" + version:
        raise ValueError(f"Expected tag v{version}")
    sections = re.split(r"^## (.+)$", changes, flags=re.M)
    headings = sections[1::2]
    if not headings or headings[0] != version:
        raise ValueError("First changelog entry must match runtime version")
    previous = None
    for heading, body in zip(headings, sections[2::2], strict=True):
        if not re.fullmatch(VERSION, heading) or not body.strip():
            raise ValueError("Expected a version and nonempty release notes")
        current = tuple(map(int, heading.split(".")))
        if previous is not None and previous <= current:
            raise ValueError("Versions must be strictly descending")
        previous = current
    return sections[2].strip()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag")
    args = parser.parse_args()
    try:
        print(notes((ROOT / "bot/src/__version__.py").read_text(),
                    (ROOT / "CHANGELOG.md").read_text(), args.tag))
    except ValueError as error:
        parser.error(str(error))
