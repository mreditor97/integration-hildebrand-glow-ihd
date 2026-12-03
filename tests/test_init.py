"""Tests for setting up and unloading the integration."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
)

from custom_components.hildebrand_glow_ihd import async_remove_config_entry_device
from custom_components.hildebrand_glow_ihd.const import DOMAIN

from .common import async_remove_device, find_device
from .const import DEVICE_ID, ENTRY_DATA, OTHER_DEVICE_ID, STATE_PAYLOAD

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.typing import (
        MqttMockHAClient,
        WebSocketGenerator,
    )


async def test_setup_and_unload(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,
    config_entry: MockConfigEntry,
) -> None:
    """The entry subscribes when set up and unsubscribes when unloaded."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data.device_id == "+"
    assert config_entry.runtime_data.topic_prefix == "glow"
    subscribed = {
        call.args[0]: call.args[2] for call in mqtt_mock.async_subscribe.call_args_list
    }
    assert subscribed["glow/+/#"] == 1

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_retries_without_mqtt(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Setup is retried later when the MQTT client isn't available."""
    config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.mqtt.async_wait_for_mqtt_client",
        return_value=False,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_blank_title_is_replaced(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """Entries from earlier versions with a blank title get one."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="",
        unique_id=f"{DOMAIN}_+",
        data=ENTRY_DATA,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.title == "Hildebrand Glow IHD"


async def test_migrate_settings_out_of_options(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """Version 1.1 entries get normalised settings in their data."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hildebrand Glow IHD",
        unique_id=f"{DOMAIN}_+",
        data=ENTRY_DATA,
        # Saved by Configure in earlier versions
        options={
            "device_id": DEVICE_ID.lower(),
            "topic_prefix": "glow/",
            "time_zone_gas": "Europe/London",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 4
    assert entry.data == {**ENTRY_DATA, "device_id": DEVICE_ID}
    assert entry.options == {"time_zone_gas": "Europe/London"}
    assert entry.unique_id == f"{DOMAIN}_{DEVICE_ID}"
    assert entry.title == f"Hildebrand Glow IHD ({DEVICE_ID})"


async def test_migrate_keeps_custom_title_and_taken_unique_id(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """Migration keeps a user's title, and a unique ID another entry has."""
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_{DEVICE_ID}",
        data={**ENTRY_DATA, "device_id": DEVICE_ID},
        minor_version=3,
    ).add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="My meter",
        unique_id=f"{DOMAIN}_{DEVICE_ID.lower()}",
        data={**ENTRY_DATA, "device_id": DEVICE_ID.lower()},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.minor_version == 4
    assert entry.title == "My meter"
    assert entry.unique_id == f"{DOMAIN}_{DEVICE_ID.lower()}"


async def test_migrate_from_future_version_fails(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """An entry made by a newer version of the integration isn't set up."""
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, version=2)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_device_can_be_removed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A Glow device can be deleted from the UI."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    device_registry = dr.async_get(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "AABBCCDDEEFF")},
    )
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    response = await async_remove_device(client, device.id, config_entry.entry_id)
    assert response["success"]
    assert device_registry.async_get(device.id) is None


async def test_removed_device_added_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A deleted device that publishes again is added again straight away."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    topic = f"glow/{DEVICE_ID}/STATE"
    async_fire_mqtt_message(hass, topic, json.dumps(STATE_PAYLOAD))
    await hass.async_block_till_done()
    device_registry = dr.async_get(hass)
    device = find_device(hass, config_entry.entry_id, DEVICE_ID)
    assert device is not None
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    response = await async_remove_device(client, device.id, config_entry.entry_id)
    assert response["success"]
    assert device_registry.async_get(device.id) is None
    assert DEVICE_ID not in config_entry.runtime_data.devices

    async_fire_mqtt_message(hass, topic, json.dumps(STATE_PAYLOAD))
    await hass.async_block_till_done()
    assert find_device(hass, config_entry.entry_id, DEVICE_ID)
    state = hass.states.get("sensor.home_ihd_hardware")
    assert state is not None
    assert state.state == "GLOW-IHD-01-1v4-SMETS2"


async def test_device_removed_when_not_loaded(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """A device can be deleted while its entry isn't loaded."""
    config_entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, DEVICE_ID)},
    )
    assert await async_remove_config_entry_device(hass, config_entry, device)


async def test_other_devices_removed_for_single_device_entry(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """Devices an entry for one device no longer reads are removed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_{DEVICE_ID}",
        data={**ENTRY_DATA, "device_id": DEVICE_ID},
        minor_version=4,
    )
    entry.add_to_hass(hass)
    device_registry = dr.async_get(hass)
    kept = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, DEVICE_ID)},
    )
    # Left behind by a Reconfigure to another device ID
    removed = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, OTHER_DEVICE_ID)},
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert device_registry.async_get(kept.id) is not None
    assert device_registry.async_get(removed.id) is None


async def test_migrate_wildcard_entry_with_custom_prefix(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """An entry for every device under another prefix gets it in its unique ID."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_+",
        data={**ENTRY_DATA, "topic_prefix": "home/glow"},
        minor_version=3,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.minor_version == 4
    assert entry.unique_id == f"{DOMAIN}_home/glow_+"


async def test_removing_device_removes_silent_issue(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Deleting a device removes the repair issue raised as it went silent."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    async_fire_mqtt_message(hass, f"glow/{DEVICE_ID}/STATE", json.dumps(STATE_PAYLOAD))
    await hass.async_block_till_done()
    issue_id = f"device_silent_{config_entry.entry_id}_{DEVICE_ID}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="device_silent",
    )
    device = find_device(hass, config_entry.entry_id, DEVICE_ID)
    assert device is not None
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    response = await async_remove_device(client, device.id, config_entry.entry_id)
    assert response["success"]
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
