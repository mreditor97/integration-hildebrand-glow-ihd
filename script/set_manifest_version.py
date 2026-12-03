#!/usr/bin/env python3
"""Set the integration's manifest.json version from a release tag.

Run by the release workflow with the published release's tag, e.g.
``python3 script/set_manifest_version.py 2.1.0``. A leading "v" is dropped.
Only the version line is changed, so the file keeps its formatting.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

MANIFEST = (
    Path(__file__).parent.parent
    / "custom_components"
    / "hildebrand_glow_ihd"
    / "manifest.json"
)

# Versions like 2.1.0, 2.1.0-beta or 2.1.0b1, as release tags are made
VERSION_PATTERN = re.compile(r"\d+\.\d+\.\d+(?:[.-]?[0-9A-Za-z]+)*")
_VERSION_LINE = re.compile(r'("version":\s*")[^"]*(")')


def version_from_tag(tag: str) -> str:
    """Return the version a release tag names, without a leading "v"."""
    version = tag.strip().removeprefix("v")
    if not VERSION_PATTERN.fullmatch(version):
        msg = f"Release tag {tag!r} isn't a version like 2.1.0"
        raise ValueError(msg)
    return version


def set_version(manifest: str, version: str) -> str:
    """Return the manifest's text with its version set."""
    updated, count = _VERSION_LINE.subn(rf"\g<1>{version}\g<2>", manifest)
    if count != 1:
        msg = "manifest.json doesn't have exactly one version key"
        raise ValueError(msg)
    return updated


def main(argv: list[str]) -> int:
    """Set the manifest's version from the tag given as the only argument."""
    if len(argv) != 1:
        sys.stderr.write("Usage: set_manifest_version.py <release tag>\n")
        return 2
    try:
        version = version_from_tag(argv[0])
        text = MANIFEST.read_text(encoding="utf-8")
        MANIFEST.write_text(set_version(text, version), encoding="utf-8")
    except ValueError as err:
        sys.stderr.write(f"{err}\n")
        return 1
    sys.stdout.write(f"manifest.json version set to {version}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
