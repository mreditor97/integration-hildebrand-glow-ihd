"""Helpers shared by the tests.

The tests also run against the oldest Home Assistant version the integration
supports, so they only use what that version has.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.helpers import device_registry as dr

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


def find_device(
    hass: HomeAssistant,
    entry_id: str,
    device_id: str,
) -> dr.DeviceEntry | None:
    """Return an entry's device for a Glow device ID, or None if there is none.

    async_get_device_by_connection is newer than the oldest Home Assistant
    version supported.
    """
    connection = (dr.CONNECTION_NETWORK_MAC, dr.format_mac(device_id))
    return next(
        (
            device
            for device in dr.async_entries_for_config_entry(
                dr.async_get(hass),
                entry_id,
            )
            if connection in device.connections
        ),
        None,
    )


async def async_remove_device(
    client: Any,
    device_id: str,
    entry_id: str,
) -> dict[str, Any]:
    """Delete a device from an entry the way the UI does, and return the reply.

    The test client's remove_device takes different arguments in different
    Home Assistant versions.
    """
    await client.send_json_auto_id(
        {
            "type": "config/device_registry/remove_config_entry",
            "config_entry_id": entry_id,
            "device_id": device_id,
        },
    )
    response: dict[str, Any] = await client.receive_json()
    return response
