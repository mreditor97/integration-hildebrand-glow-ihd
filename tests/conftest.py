"""Fixtures for the Home Assistant Hildebrand Glow IHD Integration tests."""

from __future__ import annotations

import asyncio
import reprlib
from typing import TYPE_CHECKING

import pytest
from homeassistant.util.async_ import get_scheduled_timer_handles
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hildebrand_glow_ihd.const import DOMAIN

from .const import ENTRY_DATA

if TYPE_CHECKING:
    from collections.abc import Generator


# The integration's package, which a lingering timer's callback is checked for
INTEGRATION_PACKAGE = "custom_components.hildebrand_glow_ihd"


@pytest.fixture
def expected_lingering_timers() -> bool:
    """Let timers outlive a test, so fail_on_lingering_timers can check them.

    The usual check fails on the MQTT client's housekeeping timer, which
    every test that sets up MQTT leaves behind.
    """
    return True


def _is_integration_timer(handle: asyncio.TimerHandle) -> bool:
    """Return whether a timer would call the integration's code.

    Its repr names the callback and the jobs it runs, bound methods with
    their object's class, so it is searched for the integration's package.
    """
    arepr = reprlib.aRepr
    maxstring, maxother = arepr.maxstring, arepr.maxother
    arepr.maxstring = arepr.maxother = 10_000
    try:
        return INTEGRATION_PACKAGE in repr(handle)
    finally:
        arepr.maxstring, arepr.maxother = maxstring, maxother


@pytest.fixture
def fail_on_lingering_timers(
    verify_cleanup: None,  # noqa: ARG001
) -> Generator[None]:
    """Fail a test that leaves one of the integration's timers running.

    It depends on verify_cleanup, and auto_enable_custom_integrations sets
    it up before Home Assistant, so it checks after Home Assistant has
    stopped and before verify_cleanup logs and cancels the remaining timers.
    """
    yield
    lingering = [
        handle
        for handle in get_scheduled_timer_handles(asyncio.get_event_loop())
        if not handle.cancelled() and _is_integration_timer(handle)
    ]
    if lingering:
        message = f"Lingering timers after test: {lingering!r}"
        for handle in lingering:
            handle.cancel()
        pytest.fail(message)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    fail_on_lingering_timers: None,  # noqa: ARG001
    enable_custom_integrations: None,  # noqa: ARG001
) -> Generator[None]:
    """Let Home Assistant load the integration from custom_components.

    Also checks for lingering timers, which must be set up before Home
    Assistant, as enable_custom_integrations sets it up.
    """
    yield  # noqa: PT022


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """Return a config entry that detects every Glow device."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Hildebrand Glow IHD",
        unique_id=f"{DOMAIN}_+",
        data=ENTRY_DATA,
        minor_version=3,
    )
