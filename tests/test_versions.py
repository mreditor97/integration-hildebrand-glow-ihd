"""Tests that the minimum Home Assistant version is the same everywhere."""

from __future__ import annotations

import json
import re
from pathlib import Path

from custom_components.hildebrand_glow_ihd.const import MIN_HA_VERSION

ROOT = Path(__file__).parent.parent


def test_hacs_json_matches_minimum_version() -> None:
    """hacs.json asks for the version the integration checks for."""
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["homeassistant"] == MIN_HA_VERSION


def test_readme_matches_minimum_version() -> None:
    """The README's requirements give the version the integration checks for."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    year, month, _ = MIN_HA_VERSION.split(".")
    assert f"Home Assistant {year}.{month} or newer" in readme


def test_oldest_version_ci_job_matches_minimum_version() -> None:
    """CI tests against the version the integration checks for."""
    ci = (ROOT / ".github" / "workflows" / "ci.yaml").read_text(encoding="utf-8")
    assert re.search(
        rf"Run pytest against Home Assistant {re.escape(MIN_HA_VERSION)}\n",
        ci,
    )
