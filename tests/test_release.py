"""Tests for the script that sets manifest.json's version on release."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from types import ModuleType

ROOT = Path(__file__).parent.parent


def _load_script() -> ModuleType:
    """Load the script, which isn't part of a package."""
    path = ROOT / "script" / "set_manifest_version.py"
    spec = importlib.util.spec_from_file_location("set_manifest_version", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load_script()


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("2.1.0", "2.1.0"),
        ("v2.1.0", "2.1.0"),
        (" 2.1.0\n", "2.1.0"),
        ("2.0.1-beta", "2.0.1-beta"),
        ("2.1.0b1", "2.1.0b1"),
    ],
)
def test_version_from_tag(tag: str, version: str) -> None:
    """A release tag gives the version, without a leading v."""
    assert script.version_from_tag(tag) == version


@pytest.mark.parametrize("tag", ["", "v", "latest", "2.1", "2.1.0 beta", '2.1.0"'])
def test_version_from_bad_tag(tag: str) -> None:
    """A tag that isn't a version is refused."""
    with pytest.raises(ValueError, match="isn't a version"):
        script.version_from_tag(tag)


def test_set_version_keeps_formatting() -> None:
    """Only the version changes, so the file keeps its formatting."""
    manifest = (script.MANIFEST).read_text(encoding="utf-8")
    updated = script.set_version(manifest, "9.8.7")
    assert json.loads(updated) == {**json.loads(manifest), "version": "9.8.7"}
    assert updated.replace('"9.8.7"', "") == manifest.replace(
        f'"{json.loads(manifest)["version"]}"',
        "",
    )


def test_set_version_needs_one_version_key() -> None:
    """A manifest without a version key is refused."""
    with pytest.raises(ValueError, match="exactly one version key"):
        script.set_version('{"domain": "x"}', "1.0.0")


def test_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The script sets the version in the manifest file."""
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{\n  "version": "1.0.0"\n}\n', encoding="utf-8")
    monkeypatch.setattr(script, "MANIFEST", manifest)
    assert script.main(["v1.2.3"]) == 0
    assert manifest.read_text(encoding="utf-8") == '{\n  "version": "1.2.3"\n}\n'
    assert script.main(["nope"]) == 1
    assert script.main([]) == 2
    assert manifest.read_text(encoding="utf-8") == '{\n  "version": "1.2.3"\n}\n'
