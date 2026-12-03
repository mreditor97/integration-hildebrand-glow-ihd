"""Tests for the Glow sensors."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import State
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import restore_state as rs
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from custom_components.hildebrand_glow_ihd.const import (
    AVAILABILITY_CHECK_INTERVAL,
    AVAILABILITY_TIMEOUT,
    CONF_ELECTRICITY_TARIFF_TYPE,
    CONF_ELECTRICITY_UNIT_RATE_ENTITY,
    DEVICE_SILENT_ISSUE_AFTER,
    DOMAIN,
    ELECTRICITY_TARIFF_TYPE_FIXED,
    ELECTRICITY_TARIFF_TYPE_VARIABLE,
)

from .common import find_device
from .const import (
    DEVICE_ID,
    ELECTRICITY_PAYLOAD,
    ENTRY_DATA,
    GAS_PAYLOAD,
    OTHER_DEVICE_ID,
    STATE_PAYLOAD,
)

if TYPE_CHECKING:
    from freezegun.api import FrozenDateTimeFactory
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant_custom_component.typing import MqttMockHAClient

STATE_TOPIC = f"glow/{DEVICE_ID}/STATE"
ELECTRICITY_TOPIC = f"glow/{DEVICE_ID}/SENSOR/electricitymeter"
GAS_TOPIC = f"glow/{DEVICE_ID}/SENSOR/gasmeter"

# Every sensor's unique ID, entity ID suffix and state for the test payloads.
# The unique IDs are made from the names the sensors had before they were
# translated, without "Smart Meter", and existing installs rely on them.
EXPECTED_SENSORS: list[tuple[str, str, str]] = [
    ("ihd_software_version", "ihd_software_version", "v1.8.12"),
    ("ihd_hardware", "ihd_hardware", "GLOW-IHD-01-1v4-SMETS2"),
    ("ihd_han_status", "ihd_han_status", "joined"),
    ("ihd_han_rssi", "ihd_han_rssi", "-75"),
    ("ihd_han_lqi", "ihd_han_lqi", "100"),
    ("electricity_export", "electricity_export", "0.0"),
    ("electricity_import", "electricity_import", "6613.405"),
    ("electricity_import_today", "electricity_import_today", "13.252"),
    (
        "electricity_import_this_week",
        "electricity_import_this_week",
        "141.71",
    ),
    (
        "electricity_import_this_month",
        "electricity_import_this_month",
        "293.598",
    ),
    (
        "electricity_import_unit_rate",
        "electricity_import_unit_rate",
        "0.04998",
    ),
    (
        "electricity_import_standing_charge",
        "electricity_import_standing_charge",
        "0.2403",
    ),
    ("electricity_power", "electricity_power", "951.0"),
    ("electricity_cost_today", "electricity_cost_today", "0.9"),
    # Sunday 12 June in the UK: 7 standing charges this week, 12 this month
    ("electricity_cost_this_week", "electricity_cost_this_week", "8.76"),
    ("electricity_cost_this_month", "electricity_cost_this_month", "17.56"),
    ("gas_import", "gas_import", "17940.852"),
    ("gas_import_vol", "gas_import_vol", "1500.2"),
    # The IHD reports these volumes in kWh, so they're worked out from the
    # lifetime volume, counting from the first reading
    ("gas_import_vol_today", "gas_import_vol_today", "0.0"),
    (
        "gas_import_vol_this_week",
        "gas_import_vol_this_week",
        "0.0",
    ),
    (
        "gas_import_vol_this_month",
        "gas_import_vol_this_month",
        "0.0",
    ),
    ("gas_import_today", "gas_import_today", "11.128"),
    ("gas_import_this_week", "gas_import_this_week", "104.749"),
    ("gas_import_this_month", "gas_import_this_month", "217.122"),
    # No unit rate from the supplier
    ("gas_import_unit_rate", "gas_import_unit_rate", STATE_UNKNOWN),
    (
        "gas_import_standing_charge",
        "gas_import_standing_charge",
        "0.1785",
    ),
    # The test payload has no gas unit rate, and a standing charge alone
    # would leave out the usage
    ("gas_cost_today", "gas_cost_today", "unknown"),
    # Saturday 11 June in UTC: 6 standing charges this week, 11 this month
    ("gas_cost_this_week", "gas_cost_this_week", "unknown"),
    ("gas_cost_this_month", "gas_cost_this_month", "unknown"),
]


# The sensors that are disabled by default, with their entity ID suffix and
# state for the test payloads
DISABLED_SENSORS: list[tuple[str, str, str]] = [
    ("ihd_zigbee_version", "ihd_zigbee_version", "1.2.5"),
    ("ihd_smets_version", "ihd_smets_version", "SMETS2"),
    (
        "electricity_last_reading",
        "electricity_last_reading",
        "2022-06-11T23:38:00+00:00",
    ),
    ("gas_last_reading", "gas_last_reading", "2022-06-11T20:53:52+00:00"),
]


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up a config entry."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _publish(hass: HomeAssistant, topic: str, payload: dict[str, Any] | str) -> None:
    """Publish a payload to a Glow topic."""
    async_fire_mqtt_message(
        hass,
        topic,
        payload if isinstance(payload, str) else json.dumps(payload),
    )


def _entity_id(hass: HomeAssistant, unique_id_suffix: str) -> str:
    """Return the entity ID of a sensor of the test device."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID.lower()}_{unique_id_suffix}",
    )
    assert entity_id is not None
    return entity_id


async def _publish_all(hass: HomeAssistant) -> None:
    """Publish one message of each kind for the test device."""
    _publish(hass, STATE_TOPIC, STATE_PAYLOAD)
    _publish(hass, ELECTRICITY_TOPIC, ELECTRICITY_PAYLOAD)
    _publish(hass, GAS_TOPIC, GAS_PAYLOAD)
    await hass.async_block_till_done()


async def test_sensors(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A device's sensors are added on its first message and updated."""
    await _setup(hass, config_entry)
    assert not hass.states.async_all("sensor")

    await _publish_all(hass)

    entity_registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(
        entity_registry,
        config_entry.entry_id,
    )
    assert len(entries) == len(EXPECTED_SENSORS) + len(DISABLED_SENSORS)
    for unique_id_suffix, _, _ in DISABLED_SENSORS:
        entry = entity_registry.async_get(_entity_id(hass, unique_id_suffix))
        assert entry is not None
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    for unique_id_suffix, object_id, expected_state in EXPECTED_SENSORS:
        entity_id = _entity_id(hass, unique_id_suffix)
        assert entity_id == f"sensor.home_{object_id}"
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected_state, entity_id
        assert state.attributes["device_id"] == DEVICE_ID

    device = find_device(hass, config_entry.entry_id, DEVICE_ID)
    assert device is not None
    assert device.name == "Home"
    assert device.manufacturer == "Hildebrand Technology Limited"
    assert device.model == "Glow IHD"


async def test_names(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Sensors are named after their device, then the translated name."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    state = hass.states.get(_entity_id(hass, "electricity_import"))
    assert state is not None
    assert state.attributes["friendly_name"] == ("Home Electricity: Import")


async def test_cost_last_reset(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Cost sensors reset at midnight in their meter's time zone."""
    await _setup(hass, config_entry)
    await _publish_all(hass)

    # The electricity meter is in Europe/London, 00:38 BST on 12 June
    electricity = hass.states.get(
        _entity_id(hass, "electricity_cost_today"),
    )
    assert electricity is not None
    assert electricity.attributes["last_reset"] == "2022-06-11T23:00:00+00:00"
    # The gas meter is in UTC
    gas = hass.states.get(_entity_id(hass, "gas_cost_today"))
    assert gas is not None
    assert gas.attributes["last_reset"] == "2022-06-11T00:00:00+00:00"


async def test_zero_and_error_values(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Zero lifetime readings are ignored, the power error value is unknown."""
    await _setup(hass, config_entry)
    await _publish_all(hass)

    payload = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    payload["electricitymeter"]["energy"]["import"]["cumulative"] = 0
    payload["electricitymeter"]["power"]["value"] = -8388.608
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()

    imported = hass.states.get(_entity_id(hass, "electricity_import"))
    assert imported is not None
    assert imported.state == "6613.405"
    power = hass.states.get(_entity_id(hass, "electricity_power"))
    assert power is not None
    assert power.state == STATE_UNKNOWN


async def test_price_zero_used_when_confirmed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A 0 price is shown once a second reading in a row has it."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    rate_id = _entity_id(hass, "electricity_import_unit_rate")
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    payload["electricitymeter"]["energy"]["import"]["price"]["unitrate"] = 0
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, rate_id).state == "0.04998"
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, rate_id).state == "0"


async def test_period_kwh_zero_skipped(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A drop to 0 within the day doesn't reset the day's sensors.

    The IHD sends 0 when it can't read the meter.
    """
    await _setup(hass, config_entry)
    await _publish_all(hass)
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    meter["timestamp"] = "2022-06-12T10:00:00Z"
    meter["energy"]["import"]["day"] = 0
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    today = _state(hass, _entity_id(hass, "electricity_import_today"))
    assert today.state == "13.252"
    assert _state(hass, _entity_id(hass, "electricity_cost_today")).state == "0.9"
    # A real reset at the start of a new day is used
    meter["timestamp"] = "2022-06-12T23:10:00Z"
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    today = _state(hass, _entity_id(hass, "electricity_import_today"))
    assert today.state == "0"


async def test_fixed_cost_waits_for_meter_reset(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Just after midnight, a cost with yesterday's kWh stays in yesterday."""
    await _setup(hass, config_entry)
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    energy_import = meter["energy"]["import"]
    energy_import["price"] = {"unitrate": 0.1, "standingcharge": 0.5}

    async def _reading(timestamp: str, day_kwh: float) -> State:
        meter["timestamp"] = timestamp
        energy_import["day"] = day_kwh
        _publish(hass, ELECTRICITY_TOPIC, payload)
        await hass.async_block_till_done()
        return _state(hass, _entity_id(hass, "electricity_cost_today"))

    # 23:50 GMT on Saturday 14 November 2026
    cost = await _reading("2026-11-14T23:50:00Z", 10.0)
    assert cost.state == "1.5"
    assert cost.attributes["last_reset"] == "2026-11-14T00:00:00+00:00"
    # Midnight has passed but the meter still has Saturday's kWh
    cost = await _reading("2026-11-15T00:05:00Z", 10.1)
    assert cost.state == "1.51"
    assert cost.attributes["last_reset"] == "2026-11-14T00:00:00+00:00"
    # The meter resets
    cost = await _reading("2026-11-15T00:10:00Z", 0.1)
    assert cost.state == "0.51"
    assert cost.attributes["last_reset"] == "2026-11-15T00:00:00+00:00"


async def test_device_id_not_a_mac_ignored(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Topics whose device ID isn't a MAC address aren't a Glow device's."""
    caplog.set_level(logging.DEBUG, logger="custom_components.hildebrand_glow_ihd")
    await _setup(hass, config_entry)
    _publish(hass, "glow/not-a-mac/STATE", STATE_PAYLOAD)
    await hass.async_block_till_done()
    assert not hass.states.async_all("sensor")
    assert "Ignored message on glow/not-a-mac/STATE" in caplog.text
    assert "WARNING" not in caplog.text


async def test_missing_fields(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A payload missing a sensor's field makes only that sensor unknown."""
    await _setup(hass, config_entry)
    await _publish_all(hass)

    payload = json.loads(json.dumps(STATE_PAYLOAD))
    del payload["han"]
    _publish(hass, STATE_TOPIC, payload)
    await hass.async_block_till_done()

    rssi = hass.states.get(_entity_id(hass, "ihd_han_rssi"))
    assert rssi is not None
    assert rssi.state == STATE_UNKNOWN
    software = hass.states.get(_entity_id(hass, "ihd_software_version"))
    assert software is not None
    assert software.state == "v1.8.12"


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        (STATE_TOPIC, "not json"),
        (STATE_TOPIC, "[1, 2, 3]"),
        (f"glow/{DEVICE_ID}/SENSOR/other", STATE_PAYLOAD),
    ],
)
async def test_other_messages_ignored(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    topic: str,
    payload: dict[str, Any] | str,
) -> None:
    """Messages that aren't Glow messages add no sensors and raise nothing."""
    await _setup(hass, config_entry)
    _publish(hass, topic, payload)
    await hass.async_block_till_done()
    assert not hass.states.async_all("sensor")


async def test_device_filter(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """An entry for one device ignores the others."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_{DEVICE_ID}",
        data={**ENTRY_DATA, "device_id": DEVICE_ID.lower()},
    )
    await _setup(hass, entry)
    _publish(hass, f"glow/{OTHER_DEVICE_ID}/STATE", STATE_PAYLOAD)
    await hass.async_block_till_done()
    assert not hass.states.async_all("sensor")

    _publish(hass, STATE_TOPIC, STATE_PAYLOAD)
    await hass.async_block_till_done()
    assert hass.states.get(_entity_id(hass, "ihd_hardware")) is not None


async def test_existing_entity_id_kept(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """Entities from earlier versions get the new unique ID, and keep their IDs."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Hildebrand Glow IHD",
        unique_id=f"{DOMAIN}_+",
        data=ENTRY_DATA,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    entity_registry = er.async_get(hass)
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID.lower()}_smart_meter_electricity_import",
        suggested_object_id="smart_meter_electricity_import",
        config_entry=entry,
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.minor_version == 4
    assert (
        entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{DEVICE_ID.lower()}_electricity_import",
        )
        == "sensor.smart_meter_electricity_import"
    )

    _publish(hass, ELECTRICITY_TOPIC, ELECTRICITY_PAYLOAD)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.smart_meter_electricity_import")
    assert state is not None
    assert state.state == "6613.405"
    # The migrated entity is updated, not duplicated
    await _publish_all(hass)
    assert len(
        er.async_entries_for_config_entry(entity_registry, entry.entry_id),
    ) == len(
        EXPECTED_SENSORS,
    ) + len(
        DISABLED_SENSORS,
    )


async def test_migration_skips_taken_unique_id(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An old unique ID is left alone if its new one is already taken."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_+",
        data=ENTRY_DATA,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    entity_registry = er.async_get(hass)
    old = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID.lower()}_smart_meter_electricity_import",
        config_entry=entry,
    )
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID.lower()}_electricity_import",
        config_entry=entry,
    )
    # Not a Glow sensor unique ID, left as it is
    other = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "something_else",
        config_entry=entry,
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entity_registry.async_get(old.entity_id).unique_id == (  # type: ignore[union-attr]
        f"{DEVICE_ID.lower()}_smart_meter_electricity_import"
    )
    assert entity_registry.async_get(other.entity_id).unique_id == "something_else"  # type: ignore[union-attr]
    assert "another entity has it" in caplog.text


async def test_reload_and_unload(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Sensors come back after a reload, and stop updating once unloaded."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    entity_id = _entity_id(hass, "ihd_hardware")

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    _publish(hass, STATE_TOPIC, {**STATE_PAYLOAD, "hardware": "RELOADED"})
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "RELOADED"

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    _publish(hass, STATE_TOPIC, {**STATE_PAYLOAD, "hardware": "UNLOADED"})
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_power_is_shown_in_watts(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """The IHD reports power in kW, a new sensor shows it in W."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    entity_id = _entity_id(hass, "electricity_power")
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["unit_of_measurement"] == "W"
    entry = er.async_get(hass).async_get(entity_id)
    assert entry is not None
    assert entry.options["sensor"]["suggested_display_precision"] == 0


async def test_existing_power_sensor_keeps_kilowatts(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A power sensor made by an earlier version keeps showing kW."""
    config_entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID.lower()}_electricity_power",
        suggested_object_id="home_electricity_power",
        config_entry=config_entry,
        unit_of_measurement="kW",
    )
    await _setup(hass, config_entry)
    await _publish_all(hass)
    state = hass.states.get(_entity_id(hass, "electricity_power"))
    assert state is not None
    assert state.attributes["unit_of_measurement"] == "kW"
    assert state.state == "0.951"


async def test_price_sensors_have_no_state_class(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Prices aren't totals, so they aren't added up in statistics."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    unit_rate = hass.states.get(
        _entity_id(hass, "electricity_import_unit_rate"),
    )
    assert unit_rate is not None
    assert "state_class" not in unit_rate.attributes
    assert "device_class" not in unit_rate.attributes
    assert unit_rate.attributes["unit_of_measurement"] == "GBP/kWh"
    standing_charge = hass.states.get(
        _entity_id(hass, "electricity_import_standing_charge"),
    )
    assert standing_charge is not None
    assert "state_class" not in standing_charge.attributes
    assert standing_charge.attributes["device_class"] == "monetary"


async def test_unavailable_when_device_goes_quiet(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A device's sensors go unavailable without messages, and come back."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    entity_id = _entity_id(hass, "electricity_import")

    freezer.tick(AVAILABILITY_TIMEOUT - timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "6613.405"  # type: ignore[union-attr]

    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE  # type: ignore[union-attr]
    assert f"Glow device {DEVICE_ID} hasn't published" in caplog.text

    # Any message brings back every sensor of the device
    _publish(hass, STATE_TOPIC, STATE_PAYLOAD)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "6613.405"  # type: ignore[union-attr]
    assert f"Glow device {DEVICE_ID} is publishing again" in caplog.text


async def test_device_versions(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """The device page shows the IHD's software and hardware versions."""
    await _setup(hass, config_entry)
    # The first message isn't the state, so the versions aren't known yet
    _publish(hass, ELECTRICITY_TOPIC, ELECTRICITY_PAYLOAD)
    await hass.async_block_till_done()
    device = find_device(hass, config_entry.entry_id, DEVICE_ID)
    assert device is not None
    assert device.sw_version is None

    _publish(hass, STATE_TOPIC, STATE_PAYLOAD)
    await hass.async_block_till_done()
    updated = find_device(hass, config_entry.entry_id, DEVICE_ID)
    assert updated is not None
    assert updated.sw_version == "v1.8.12"
    assert updated.hw_version == "GLOW-IHD-01-1v4-SMETS2"

    _publish(hass, STATE_TOPIC, {**STATE_PAYLOAD, "software": "v1.9.0"})
    await hass.async_block_till_done()
    updated = find_device(hass, config_entry.entry_id, DEVICE_ID)
    assert updated is not None
    assert updated.sw_version == "v1.9.0"


async def test_device_versions_from_first_message(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A device whose first message is its state gets its versions straight away."""
    await _setup(hass, config_entry)
    _publish(hass, STATE_TOPIC, STATE_PAYLOAD)
    await hass.async_block_till_done()
    device = find_device(hass, config_entry.entry_id, DEVICE_ID)
    assert device is not None
    assert device.sw_version == "v1.8.12"


async def test_repair_issue_when_nothing_heard(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A repair issue is raised if no device publishes, and removed when one does."""
    await _setup(hass, config_entry)
    issue_id = f"no_messages_{config_entry.entry_id}"
    issue_registry = ir.async_get(hass)

    freezer.tick(AVAILABILITY_TIMEOUT + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {
        "title": "Hildebrand Glow IHD",
        "topic": "glow/+/#",
        "minutes": "15",
    }

    _publish(hass, STATE_TOPIC, STATE_PAYLOAD)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_no_repair_issue_when_heard(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """No repair issue is raised once a device has published."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    freezer.tick(AVAILABILITY_TIMEOUT + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert not ir.async_get(hass).async_get_issue(
        DOMAIN,
        f"no_messages_{config_entry.entry_id}",
    )


async def test_repair_issue_when_device_silent(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A repair issue is raised for a device silent for hours, until it publishes."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    issue_id = f"device_silent_{config_entry.entry_id}_{DEVICE_ID}"
    issue_registry = ir.async_get(hass)

    freezer.tick(DEVICE_SILENT_ISSUE_AFTER - AVAILABILITY_CHECK_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    freezer.tick(AVAILABILITY_CHECK_INTERVAL * 2)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    issue = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "device_silent"
    assert issue.translation_placeholders == {
        "name": "Home",
        "device_id": DEVICE_ID,
        "title": "Hildebrand Glow IHD",
        "hours": "6",
    }

    _publish(hass, STATE_TOPIC, STATE_PAYLOAD)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None

    # It is raised again if the device goes silent again
    freezer.tick(DEVICE_SILENT_ISSUE_AFTER + AVAILABILITY_CHECK_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    # Unloading the entry removes it
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_disabled_sensors(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """The sensors that are off by default report their values once enabled."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    entity_registry = er.async_get(hass)
    for unique_id_suffix, _, _ in DISABLED_SENSORS:
        entity_registry.async_update_entity(
            _entity_id(hass, unique_id_suffix),
            disabled_by=None,
        )
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    await _publish_all(hass)

    for unique_id_suffix, object_id, expected_state in DISABLED_SENSORS:
        entity_id = _entity_id(hass, unique_id_suffix)
        assert entity_id == f"sensor.home_{object_id}"
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected_state, entity_id


@pytest.mark.parametrize("bad_value", ["not a number", "nan", True, [1], {"a": 1}])
async def test_unusable_value_logged_once(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
    bad_value: Any,
) -> None:
    """An unusable value makes the sensor unknown, and is warned about once."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    entity_id = _entity_id(hass, "electricity_power")

    payload = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    payload["electricitymeter"]["power"]["value"] = bad_value
    _publish(hass, ELECTRICITY_TOPIC, payload)
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_UNKNOWN
    warnings = [
        record
        for record in caplog.records
        if record.levelname == "WARNING" and "Unusable value" in record.message
    ]
    assert len(warnings) == 1
    # The other sensors of the message are still updated
    imported = hass.states.get(_entity_id(hass, "electricity_import"))
    assert imported is not None
    assert imported.state == "6613.405"

    _publish(hass, ELECTRICITY_TOPIC, ELECTRICITY_PAYLOAD)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "951.0"
    assert "Usable values for" in caplog.text


async def test_numeric_text_is_used(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A number sent as text is used as the number."""
    await _setup(hass, config_entry)
    payload = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    payload["electricitymeter"]["power"]["value"] = "1.5"
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    state = hass.states.get(_entity_id(hass, "electricity_power"))
    assert state is not None
    assert state.state == "1500.0"


async def test_unreadable_payload_logged_once(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A topic that keeps sending unreadable payloads is warned about once."""
    await _setup(hass, config_entry)
    for _ in range(3):
        _publish(hass, STATE_TOPIC, "not json")
    await hass.async_block_till_done()
    warnings = [
        record
        for record in caplog.records
        if record.levelname == "WARNING" and "isn't a JSON object" in record.message
    ]
    assert len(warnings) == 1
    assert not hass.states.async_all("sensor")

    _publish(hass, STATE_TOPIC, STATE_PAYLOAD)
    await hass.async_block_till_done()
    assert f"Messages on {STATE_TOPIC} can be read again" in caplog.text


async def test_unknown_topic_not_warned(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Messages on topics the integration doesn't use aren't warned about."""
    await _setup(hass, config_entry)
    _publish(hass, f"glow/{DEVICE_ID}/SENSOR/other", "not json")
    await hass.async_block_till_done()
    assert "WARNING" not in [record.levelname for record in caplog.records]


async def test_existing_device_renamed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Devices named by earlier versions get the name without "Smart Meter"."""
    config_entry.add_to_hass(hass)
    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, DEVICE_ID)},
        name=f"Glow Smart Meter {DEVICE_ID}",
        model="Glow Smart Meter IHD",
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _publish_all(hass)

    device = find_device(hass, config_entry.entry_id, DEVICE_ID)
    assert device is not None
    assert device.name == "Home"
    assert device.model == "Glow IHD"


async def test_entry_without_name_keeps_old_device_name(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """Entries made before setup asked for a name keep their device names."""
    data = {key: value for key, value in ENTRY_DATA.items() if key != "name"}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_+",
        data=data,
        minor_version=3,
    )
    await _setup(hass, entry)
    await _publish_all(hass)
    device = find_device(hass, entry.entry_id, DEVICE_ID)
    assert device is not None
    assert device.name == f"Glow {DEVICE_ID}"
    assert (
        _entity_id(hass, "electricity_import")
        == f"sensor.glow_{DEVICE_ID.lower()}_electricity_import"
    )


@pytest.mark.parametrize(
    ("old_entity_id", "expected_entity_id"),
    [
        # Made from the unique ID by an earlier version, renamed
        (
            f"sensor.{DEVICE_ID.lower()}_electricity_import",
            "sensor.home_electricity_import",
        ),
        # Changed by the user, left alone
        ("sensor.my_meter", "sensor.my_meter"),
    ],
)
async def test_device_id_entity_ids_renamed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    old_entity_id: str,
    expected_entity_id: str,
) -> None:
    """Entity IDs made from the device ID get the name given at setup."""
    config_entry.add_to_hass(hass)
    entity_registry = er.async_get(hass)
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID.lower()}_electricity_import",
        suggested_object_id=old_entity_id.removeprefix("sensor."),
        config_entry=config_entry,
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _publish_all(hass)
    await hass.async_block_till_done()

    assert _entity_id(hass, "electricity_import") == expected_entity_id
    state = hass.states.get(expected_entity_id)
    assert state is not None
    assert state.state == "6613.405"
    if old_entity_id != expected_entity_id:
        assert hass.states.get(old_entity_id) is None


async def test_device_id_entity_id_kept_without_name(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
) -> None:
    """Entries without a name keep entity IDs made from the device ID."""
    data = {key: value for key, value in ENTRY_DATA.items() if key != "name"}
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_+",
        data=data,
        minor_version=3,
    )
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID.lower()}_electricity_import",
        suggested_object_id=f"{DEVICE_ID.lower()}_electricity_import",
        config_entry=entry,
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await _publish_all(hass)
    assert (
        _entity_id(hass, "electricity_import")
        == f"sensor.{DEVICE_ID.lower()}_electricity_import"
    )


async def test_rename_skipped_when_taken(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """An entity ID isn't renamed onto one another entity already has."""
    config_entry.add_to_hass(hass)
    entity_registry = er.async_get(hass)
    entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID.lower()}_electricity_import",
        suggested_object_id=f"{DEVICE_ID.lower()}_electricity_import",
        config_entry=config_entry,
    )
    entity_registry.async_get_or_create(
        "sensor",
        "other",
        "taken",
        suggested_object_id="home_electricity_import",
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _publish_all(hass)
    assert (
        _entity_id(hass, "electricity_import")
        == f"sensor.{DEVICE_ID.lower()}_electricity_import"
    )


async def test_unavailable_until_first_reading(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Sensors without a reading yet are unavailable, not unknown."""
    await _setup(hass, config_entry)
    _publish(hass, STATE_TOPIC, STATE_PAYLOAD)
    await hass.async_block_till_done()

    hardware = hass.states.get(_entity_id(hass, "ihd_hardware"))
    assert hardware is not None
    assert hardware.state == "GLOW-IHD-01-1v4-SMETS2"

    # The first reading's 0 unit rate isn't used until the next confirms it
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    payload["electricitymeter"]["energy"]["import"]["price"]["unitrate"] = 0
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    rate = hass.states.get(_entity_id(hass, "electricity_import_unit_rate"))
    assert rate is not None
    assert rate.state == STATE_UNAVAILABLE

    _publish(hass, ELECTRICITY_TOPIC, ELECTRICITY_PAYLOAD)
    await hass.async_block_till_done()
    cost = hass.states.get(_entity_id(hass, "electricity_cost_today"))
    assert cost is not None
    assert cost.state == "0.9"
    # Gas hasn't reported yet, so it has no sensors, e.g. in a home without gas
    assert (
        er.async_get(hass).async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{DEVICE_ID.lower()}_gas_import",
        )
        is None
    )


def _state(hass: HomeAssistant, entity_id: str) -> State:
    """Return the state of an entity that must exist."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def test_period_cost(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The week's and month's cost come from the IHD's kWh for them."""
    await _setup(hass, config_entry)
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    # Monday 9 November 2026, 20:32 in the UK (GMT)
    meter["timestamp"] = "2026-11-09T20:32:19Z"
    meter["energy"]["import"].update(
        {
            "day": 4.761,
            "week": 4.761,
            "month": 45.959,
            "price": {"unitrate": 0.2061, "standingcharge": 0.4781},
        },
    )
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()

    today = _state(hass, _entity_id(hass, "electricity_cost_today"))
    week = _state(hass, _entity_id(hass, "electricity_cost_this_week"))
    month = _state(hass, _entity_id(hass, "electricity_cost_this_month"))
    # The first day of the week costs the same as today
    assert today.state == week.state == "1.46"
    assert week.attributes["last_reset"] == "2026-11-09T00:00:00+00:00"
    # 9 standing charges and 45.959 kWh
    assert month.state == "13.78"
    assert month.attributes["last_reset"] == "2026-11-01T00:00:00+00:00"
    assert month.attributes["state_class"] == "total"

    # Without a timestamp the reading is taken to be from when it arrived,
    # Tuesday morning, the second day of the week
    freezer.move_to("2026-11-10T08:00:00Z")
    del meter["timestamp"]
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    week = _state(hass, _entity_id(hass, "electricity_cost_this_week"))
    assert week.state == "1.94"


async def test_variable_electricity_cost_tracks_rate_changes_and_meter_day(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Variable mode uses the previous rate for each energy increment."""
    variable_entry = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data={
            **config_entry.data,
            CONF_ELECTRICITY_TARIFF_TYPE: ELECTRICITY_TARIFF_TYPE_VARIABLE,
        },
        minor_version=config_entry.minor_version,
    )
    await _setup(hass, variable_entry)

    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    energy_import = meter["energy"]["import"]
    meter["timestamp"] = "2026-11-14T10:00:00Z"
    energy_import.update(
        {"day": 10.0, "price": {"unitrate": 0.1, "standingcharge": 0.5}},
    )
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    cost = _state(hass, _entity_id(hass, "electricity_cost_today"))
    assert cost.state == "1.5"
    entity_registry = er.async_get(hass)
    assert (
        entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{DEVICE_ID.lower()}_electricity_import_this_week",
        )
        is not None
    )
    for interval in ("week", "month"):
        assert entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{DEVICE_ID.lower()}_electricity_cost_this_{interval}",
        )

    meter["timestamp"] = "2026-11-14T11:00:00Z"
    energy_import.update(
        {"day": 12.0, "price": {"unitrate": 0.3, "standingcharge": 0.5}},
    )
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    cost = _state(hass, _entity_id(hass, "electricity_cost_today"))
    assert cost.state == "1.7"

    meter["timestamp"] = "2026-11-14T12:00:00Z"
    energy_import["day"] = 13.5
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    cost = _state(hass, _entity_id(hass, "electricity_cost_today"))
    assert cost.state == "2.15"

    meter["timestamp"] = "2026-11-15T01:00:00Z"
    energy_import.update(
        {"day": 1.0, "price": {"unitrate": 0.4, "standingcharge": 0.5}},
    )
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    cost = _state(hass, _entity_id(hass, "electricity_cost_today"))
    assert cost.state == "0.9"
    assert cost.attributes["last_reset"] == "2026-11-15T00:00:00+00:00"


async def test_variable_electricity_cost_restores_tracker(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """The previous reading and rate survive Home Assistant restarts."""
    variable_entry = MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data={
            **config_entry.data,
            CONF_ELECTRICITY_TARIFF_TYPE: ELECTRICITY_TARIFF_TYPE_VARIABLE,
        },
        minor_version=config_entry.minor_version,
    )
    stored = {
        "energy_cost": 1.2,
        "previous_kwh": 10.0,
        "previous_rate": 0.1,
        "standing_charge": 0.5,
        "last_reset": "2026-11-14T00:00:00+00:00",
        "last_message_time": "2026-11-14T10:00:00+00:00",
    }
    mock_restore_cache_with_extra_data(
        hass,
        [(State("sensor.home_electricity_cost_today", "1.7"), stored)],
    )
    await _setup(hass, variable_entry)

    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    meter["timestamp"] = "2026-11-14T11:00:00Z"
    meter["energy"]["import"].update(
        {"day": 12.0, "price": {"unitrate": 0.3, "standingcharge": 0.5}},
    )
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()

    cost = _state(hass, _entity_id(hass, "electricity_cost_today"))
    assert cost.state == "1.9"


def _variable_entry(config_entry: MockConfigEntry) -> MockConfigEntry:
    """Return a copy of the test entry with a variable tariff."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data={
            **config_entry.data,
            CONF_ELECTRICITY_TARIFF_TYPE: ELECTRICITY_TARIFF_TYPE_VARIABLE,
        },
        minor_version=config_entry.minor_version,
    )


async def test_variable_electricity_cost_meter_resets_after_midnight(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Yesterday's kWh in a reading after midnight doesn't stay in the cost."""
    await _setup(hass, _variable_entry(config_entry))
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    energy_import = meter["energy"]["import"]
    energy_import["price"] = {"unitrate": 0.1, "standingcharge": 0.5}
    for timestamp, day_kwh in (
        ("2026-11-14T23:59:00Z", 10.0),
        # The meter hasn't reset its day's kWh yet
        ("2026-11-15T00:00:10Z", 10.0),
        ("2026-11-15T00:01:10Z", 0.05),
        ("2026-11-15T06:00:00Z", 2.0),
    ):
        meter["timestamp"] = timestamp
        energy_import["day"] = day_kwh
        _publish(hass, ELECTRICITY_TOPIC, payload)
        await hass.async_block_till_done()
    cost = _state(hass, _entity_id(hass, "electricity_cost_today"))
    assert cost.state == "0.7"
    assert cost.attributes["last_reset"] == "2026-11-15T00:00:00+00:00"


@pytest.mark.parametrize(
    "price",
    [None, {"unitrate": None, "standingcharge": None}],
)
async def test_variable_electricity_cost_without_tariff_data(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    price: dict[str, Any] | None,
) -> None:
    """The cost is unknown until the supplier sends tariff data."""
    await _setup(hass, _variable_entry(config_entry))
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    payload["electricitymeter"]["energy"]["import"]["price"] = price
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, _entity_id(hass, "electricity_cost_today")).state == (
        STATE_UNKNOWN
    )


async def test_variable_electricity_cost_unreadable_payload(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A payload without the day's kWh makes the cost unknown."""
    await _setup(hass, _variable_entry(config_entry))
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    del payload["electricitymeter"]["energy"]["import"]["day"]
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, _entity_id(hass, "electricity_cost_today")).state == (
        STATE_UNKNOWN
    )


async def test_variable_electricity_cost_without_reading_time(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A reading without a time is taken to be from when it arrived."""
    freezer.move_to("2026-11-14T10:00:00Z")
    await _setup(hass, _variable_entry(config_entry))
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    del payload["electricitymeter"]["timestamp"]
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    cost = _state(hass, _entity_id(hass, "electricity_cost_today"))
    assert cost.state == "0.9"
    assert cost.attributes["last_reset"] == "2026-11-14T00:00:00+00:00"


async def test_variable_electricity_cost_ignores_older_reading(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A late reading with a lower kWh doesn't change the cost."""
    await _setup(hass, _variable_entry(config_entry))
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    energy_import = meter["energy"]["import"]
    energy_import["price"] = {"unitrate": 0.1, "standingcharge": 0.5}
    for timestamp, day_kwh in (
        ("2026-11-14T11:00:00Z", 10.0),
        ("2026-11-14T10:00:00Z", 8.0),
    ):
        meter["timestamp"] = timestamp
        energy_import["day"] = day_kwh
        _publish(hass, ELECTRICITY_TOPIC, payload)
        await hass.async_block_till_done()
    assert _state(hass, _entity_id(hass, "electricity_cost_today")).state == "1.5"


async def test_variable_electricity_cost_starts_afresh_after_fixed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A spell on a fixed tariff clears the variable tariff's stored cost."""
    variable_entry = _variable_entry(config_entry)
    await _setup(hass, variable_entry)
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    energy_import = meter["energy"]["import"]
    meter["timestamp"] = "2026-11-14T10:00:00Z"
    energy_import.update(
        {"day": 10.0, "price": {"unitrate": 0.1, "standingcharge": 0.5}},
    )
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    entity_id = _entity_id(hass, "electricity_cost_today")

    async def _change_tariff(tariff_type: str) -> None:
        result = await hass.config_entries.options.async_init(
            variable_entry.entry_id,
        )
        await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "time_zone_electricity": "Europe/London",
                "time_zone_gas": "UTC",
                CONF_ELECTRICITY_TARIFF_TYPE: tariff_type,
            },
        )
        await hass.async_block_till_done()

    await _change_tariff(ELECTRICITY_TARIFF_TYPE_FIXED)
    # 10 kWh used while on the fixed tariff
    meter["timestamp"] = "2026-11-14T12:00:00Z"
    energy_import.update(
        {"day": 20.0, "price": {"unitrate": 0.3, "standingcharge": 0.5}},
    )
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, entity_id).state == "6.5"

    await _change_tariff(ELECTRICITY_TARIFF_TYPE_VARIABLE)
    meter["timestamp"] = "2026-11-14T13:00:00Z"
    energy_import["day"] = 21.0
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    # The day so far is priced at the current rate. Counting on from the
    # stored 10 kWh would have priced the 10 kWh used since at 0.1.
    assert _state(hass, entity_id).state == "6.8"


async def test_variable_electricity_cost_unit_rate_sensor(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The unit rate is read from a sensor when one is set."""
    variable_entry = _variable_entry(config_entry)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=variable_entry.title,
        unique_id=variable_entry.unique_id,
        data=variable_entry.data,
        options={CONF_ELECTRICITY_UNIT_RATE_ENTITY: "sensor.current_rate"},
        minor_version=variable_entry.minor_version,
    )
    hass.states.async_set(
        "sensor.current_rate",
        "0.25",
        {"unit_of_measurement": "GBP/kWh"},
    )
    await _setup(hass, entry)
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    energy_import = meter["energy"]["import"]
    energy_import["price"] = {"unitrate": 0.1, "standingcharge": 0.5}

    async def _reading(timestamp: str, day_kwh: float) -> str:
        meter["timestamp"] = timestamp
        energy_import["day"] = day_kwh
        _publish(hass, ELECTRICITY_TOPIC, payload)
        await hass.async_block_till_done()
        return _state(hass, _entity_id(hass, "electricity_cost_today")).state

    # The sensor's rate, not the IHD's 0.1
    assert await _reading("2026-11-14T10:00:00Z", 10.0) == "3.0"
    # The rate changes to 30p, the 2 kWh since were used at 0.25
    hass.states.async_set("sensor.current_rate", "30", {"unit_of_measurement": "p/kWh"})
    assert await _reading("2026-11-14T10:30:00Z", 12.0) == "3.5"
    # The sensor can't be read, so the IHD's rate is used from now
    hass.states.async_set("sensor.current_rate", "unavailable")
    assert await _reading("2026-11-14T11:00:00Z", 13.0) == "3.8"
    assert await _reading("2026-11-14T11:30:00Z", 14.0) == "3.9"
    # It can be read again
    hass.states.async_set(
        "sensor.current_rate",
        "0.2",
        {"unit_of_measurement": "GBP/kWh"},
    )
    assert await _reading("2026-11-14T12:00:00Z", 15.0) == "4.0"
    assert await _reading("2026-11-14T12:30:00Z", 16.0) == "4.2"
    hass.states.async_remove("sensor.current_rate")
    assert await _reading("2026-11-14T13:00:00Z", 17.0) == "4.4"
    # A unit that isn't a unit rate is logged once
    hass.states.async_set("sensor.current_rate", "0.2", {"unit_of_measurement": "W"})
    assert await _reading("2026-11-14T13:30:00Z", 18.0) == "4.5"
    assert await _reading("2026-11-14T14:00:00Z", 19.0) == "4.6"
    assert caplog.text.count("Can't read the unit rate from sensor.current_rate") == 1


async def test_variable_tariff_keeps_period_electricity_costs(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """On a variable tariff the week's and month's costs are added up too."""
    await _setup(hass, _variable_entry(config_entry))
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    energy_import = meter["energy"]["import"]
    # Saturday 14 November 2026, the sixth day of the week
    meter["timestamp"] = "2026-11-14T10:00:00Z"
    energy_import.update(
        {
            "day": 10.0,
            "week": 50.0,
            "month": 100.0,
            "price": {"unitrate": 0.1, "standingcharge": 0.5},
        },
    )
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    week = _state(hass, _entity_id(hass, "electricity_cost_this_week"))
    month = _state(hass, _entity_id(hass, "electricity_cost_this_month"))
    # 6 standing charges and 50 kWh at the current rate
    assert week.state == "8.0"
    assert week.attributes["last_reset"] == "2026-11-09T00:00:00+00:00"
    # 14 standing charges and 100 kWh
    assert month.state == "17.0"
    assert month.attributes["last_reset"] == "2026-11-01T00:00:00+00:00"

    # The rate changes, the 2 kWh since are priced at the rate before
    meter["timestamp"] = "2026-11-14T11:00:00Z"
    energy_import.update(
        {
            "day": 12.0,
            "week": 52.0,
            "month": 102.0,
            "price": {"unitrate": 0.3, "standingcharge": 0.5},
        },
    )
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, _entity_id(hass, "electricity_cost_this_week")).state == ("8.2")
    meter["timestamp"] = "2026-11-14T12:00:00Z"
    energy_import.update({"day": 13.0, "week": 53.0, "month": 103.0})
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, _entity_id(hass, "electricity_cost_this_week")).state == ("8.5")
    assert _state(hass, _entity_id(hass, "electricity_cost_this_month")).state == (
        "17.5"
    )


async def test_variable_cost_shares_usage_between_unit_rate_changes(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Changes in the unit rate sensor between readings are priced by time."""
    variable_entry = _variable_entry(config_entry)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=variable_entry.title,
        unique_id=variable_entry.unique_id,
        data=variable_entry.data,
        options={CONF_ELECTRICITY_UNIT_RATE_ENTITY: "sensor.current_rate"},
        minor_version=variable_entry.minor_version,
    )
    freezer.move_to("2026-11-14T10:00:00Z")
    hass.states.async_set(
        "sensor.current_rate",
        "0.2",
        {"unit_of_measurement": "GBP/kWh"},
    )
    await _setup(hass, entry)
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    meter = payload["electricitymeter"]
    energy_import = meter["energy"]["import"]
    energy_import["price"] = {"unitrate": 0.1, "standingcharge": 0.5}
    meter["timestamp"] = "2026-11-14T10:00:00Z"
    energy_import["day"] = 10.0
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, _entity_id(hass, "electricity_cost_today")).state == "2.5"

    # Half an hour in, the rate goes up to 0.4
    freezer.move_to("2026-11-14T10:30:00Z")
    hass.states.async_set(
        "sensor.current_rate",
        "40",
        {"unit_of_measurement": "p/kWh"},
    )
    await hass.async_block_till_done()
    freezer.move_to("2026-11-14T11:00:00Z")
    meter["timestamp"] = "2026-11-14T11:00:00Z"
    energy_import["day"] = 12.0
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    # 1 kWh at 0.2 and 1 kWh at 0.4
    assert _state(hass, _entity_id(hass, "electricity_cost_today")).state == "3.1"


async def test_period_costs_issue_removed(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """The issue earlier versions raised for removed cost sensors goes away."""
    entry = _variable_entry(config_entry)
    issue_id = f"period_costs_removed_{entry.entry_id}"
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="period_costs_removed",
    )
    await _setup(hass, entry)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


def _gas_payload(timestamp: str, volume: float, units: str = "kWh") -> dict[str, Any]:
    """Return the test gas payload with another time and lifetime volume."""
    payload: dict[str, Any] = json.loads(json.dumps(GAS_PAYLOAD))
    payload["gasmeter"]["timestamp"] = timestamp
    energy_import = payload["gasmeter"]["energy"]["import"]
    energy_import["cumulativevol"] = volume
    energy_import["dayweekmonthvolunits"] = units
    return payload


def _gas_period_states(hass: HomeAssistant) -> tuple[str, str, str]:
    """Return the states of the gas volume today, this week and this month."""
    states = []
    for suffix in ("today", "this_week", "this_month"):
        state = hass.states.get(_entity_id(hass, f"gas_import_vol_{suffix}"))
        assert state is not None
        states.append(state.state)
    return (states[0], states[1], states[2])


async def test_gas_period_volumes_calculated(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Volumes the IHD reports in kWh are worked out from the lifetime one."""
    await _setup(hass, config_entry)
    # Saturday 11 June 2022, the gas meter is in UTC
    _publish(hass, GAS_TOPIC, _gas_payload("2022-06-11T20:00:00Z", 1500.2))
    await hass.async_block_till_done()
    assert _gas_period_states(hass) == ("0.0", "0.0", "0.0")

    _publish(hass, GAS_TOPIC, _gas_payload("2022-06-11T23:45:00Z", 1501.0))
    await hass.async_block_till_done()
    assert _gas_period_states(hass) == ("0.8", "0.8", "0.8")

    # Half of the gas used between the readings either side of midnight is
    # Sunday's. The week starts on Monday, so it carries on.
    _publish(hass, GAS_TOPIC, _gas_payload("2022-06-12T00:15:00Z", 1501.2))
    await hass.async_block_till_done()
    assert _gas_period_states(hass) == ("0.1", "1.0", "1.0")

    # An older reading is ignored
    _publish(hass, GAS_TOPIC, _gas_payload("2022-06-12T00:05:00Z", 1501.1))
    await hass.async_block_till_done()
    assert _gas_period_states(hass) == ("0.1", "1.0", "1.0")

    # A reading of 0 is the IHD not reading the meter
    _publish(hass, GAS_TOPIC, _gas_payload("2022-06-12T00:30:00Z", 0))
    await hass.async_block_till_done()
    assert _gas_period_states(hass) == (STATE_UNKNOWN,) * 3

    # So is a payload without the lifetime volume
    payload = _gas_payload("2022-06-12T00:45:00Z", 1501.4)
    del payload["gasmeter"]["energy"]["import"]["cumulativevol"]
    _publish(hass, GAS_TOPIC, payload)
    await hass.async_block_till_done()
    assert _gas_period_states(hass) == (STATE_UNKNOWN,) * 3

    # The volume is kept since the last good reading
    _publish(hass, GAS_TOPIC, _gas_payload("2022-06-12T01:00:00Z", 1501.5))
    await hass.async_block_till_done()
    assert _gas_period_states(hass) == ("0.4", "1.3", "1.3")


async def test_gas_period_volumes_from_ihd(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """The IHD's own volumes are used when it reports them in m³."""
    await _setup(hass, config_entry)
    _publish(hass, GAS_TOPIC, _gas_payload("2022-06-11T20:00:00Z", 1500.2, "m3"))
    await hass.async_block_till_done()
    assert _gas_period_states(hass) == ("1.1", "2.2", "3.3")


async def test_gas_period_volumes_restored(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """The reading at the start of each period is kept across restarts."""
    stored = {
        "period_start": "2022-06-11T00:00:00+00:00",
        "start_volume": 1499.0,
        "last_volume": 1500.0,
        "last_time": "2022-06-11T19:00:00+00:00",
    }
    mock_restore_cache_with_extra_data(
        hass,
        [
            (State("sensor.home_gas_import_vol_today", "1.0"), stored),
            (
                State("sensor.home_gas_import_vol_this_week", "1.0"),
                # Stored by a restart before the week started, then nothing
                # was heard for 7 days
                {
                    **stored,
                    "period_start": "2022-05-30T00:00:00+00:00",
                    "last_time": "2022-06-05T20:00:00+00:00",
                },
            ),
            (
                State("sensor.home_gas_import_vol_this_month", "1.0"),
                {"start_volume": "unusable"},
            ),
        ],
    )
    await _setup(hass, config_entry)
    _publish(hass, GAS_TOPIC, _gas_payload("2022-06-12T20:00:00Z", 1502.6))
    await hass.async_block_till_done()
    # 2.6 m³ was used in the 25 hours since the last reading, today's share
    # is the 20 hours since midnight. This week started 4 hours after the
    # last reading 7 days ago, so 4 of those 168 hours are last week's. The
    # month's stored state is unusable, so it counts from this reading.
    assert _gas_period_states(hass) == ("2.08", "2.538", "0.0")

    stored_states = {
        stored_state.state.entity_id: stored_state.extra_data
        for stored_state in rs.async_get(hass).async_get_stored_states()
    }
    extra_data = stored_states["sensor.home_gas_import_vol_today"]
    assert extra_data is not None
    assert extra_data.as_dict() == {
        "period_start": "2022-06-12T00:00:00+00:00",
        "start_volume": pytest.approx(1500.52),
        "last_volume": 1502.6,
        "last_time": "2022-06-12T20:00:00+00:00",
    }


async def test_unit_rate_in_use_only_on_variable_tariff(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """A fixed tariff has no unit rate in use sensor."""
    await _setup(hass, config_entry)
    await _publish_all(hass)
    assert not er.async_get(hass).async_get_entity_id(
        "sensor",
        DOMAIN,
        f"{DEVICE_ID.lower()}_electricity_unit_rate_in_use",
    )


async def test_unit_rate_in_use_from_ihd(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """Without a unit rate sensor the IHD's rate is in use."""
    await _setup(hass, _variable_entry(config_entry))
    await _publish_all(hass)
    state = _state(hass, _entity_id(hass, "electricity_unit_rate_in_use"))
    assert state.state == "0.04998"
    assert state.attributes["source"] == "ihd"
    assert state.attributes["unit_of_measurement"] == "GBP/kWh"

    # A 0 is only taken once the next reading confirms it
    payload: dict[str, Any] = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    payload["electricitymeter"]["energy"]["import"]["price"]["unitrate"] = 0
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, state.entity_id).state == "0.04998"
    _publish(hass, ELECTRICITY_TOPIC, payload)
    await hass.async_block_till_done()
    assert _state(hass, state.entity_id).state == "0"


async def test_unit_rate_in_use_from_sensor(
    hass: HomeAssistant,
    mqtt_mock: MqttMockHAClient,  # noqa: ARG001
    config_entry: MockConfigEntry,
) -> None:
    """The unit rate sensor's rate is in use while it can be read."""
    variable_entry = _variable_entry(config_entry)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=variable_entry.title,
        unique_id=variable_entry.unique_id,
        data=variable_entry.data,
        options={CONF_ELECTRICITY_UNIT_RATE_ENTITY: "sensor.current_rate"},
        minor_version=variable_entry.minor_version,
    )
    hass.states.async_set(
        "sensor.current_rate",
        "0.25",
        {"unit_of_measurement": "GBP/kWh"},
    )
    await _setup(hass, entry)
    await _publish_all(hass)
    entity_id = _entity_id(hass, "electricity_unit_rate_in_use")
    state = _state(hass, entity_id)
    assert state.state == "0.25"
    assert state.attributes["source"] == "sensor.current_rate"

    # It follows the sensor's changes straight away
    hass.states.async_set("sensor.current_rate", "30", {"unit_of_measurement": "p/kWh"})
    await hass.async_block_till_done()
    assert _state(hass, entity_id).state == "0.3"

    # The IHD's rate is in use while the sensor can't be read
    hass.states.async_set("sensor.current_rate", "unavailable")
    await hass.async_block_till_done()
    state = _state(hass, entity_id)
    assert state.state == "0.04998"
    assert state.attributes["source"] == "ihd"
