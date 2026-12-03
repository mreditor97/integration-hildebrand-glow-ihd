"""Sensors for the Home Assistant Hildebrand Glow IHD Integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from homeassistant.components import mqtt
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    SIGNAL_STRENGTH_DECIBELS,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfVolume,
)
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_RATE_SOURCE,
    AVAILABILITY_CHECK_INTERVAL,
    AVAILABILITY_TIMEOUT,
    DEFAULT_DEVICE_ID,
    DEFAULT_NAME,
    DEVICE_SILENT_ISSUE_AFTER,
    DOMAIN,
    ELECTRICITY_TARIFF_TYPE_VARIABLE,
    POWER_ERROR_VALUE,
    RATE_SOURCE_IHD,
    MeterInterval,
    TopicKind,
)
from .entity import GlowEntity
from .helpers import (
    InvalidValueError,
    MeterPeriod,
    PeriodReading,
    PeriodVolume,
    VariablePeriodCost,
    ZeroFilter,
    calculate_cost_today,
    calculate_period_cost,
    days_into_interval,
    determine_last_reset,
    device_silent_issue_id,
    device_versions,
    electricity_period_reading,
    gas_volume,
    no_messages_issue_id,
    parse_message,
    parse_topic,
    payload_timestamp,
    period_costs_removed_issue_id,
    period_reading_time,
    subscription_topic,
    unit_rate_from_state,
    validate_state_value,
)
from .models import GlowDeviceState

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime, tzinfo

    from homeassistant.components.mqtt import ReceiveMessage
    from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from .helpers import GlowMessage
    from .models import GlowConfigEntry

_LOGGER = logging.getLogger(__name__)

# The sensors are updated from MQTT messages, nothing is polled
PARALLEL_UPDATES = 0

# Example payloads:
# glow/XXXXXXYYYYYY/STATE                   {"software":"v1.8.12","timestamp":"2022-06-11T20:54:53Z","hardware":"GLOW-IHD-01-1v4-SMETS2","ethmac":"1234567890AB","smetsversion":"SMETS2","eui":"12:34:56:78:91:23:45","zigbee":"1.2.5","han":{"rssi":-75,"status":"joined","lqi":100}}  # noqa: E501
# glow/XXXXXXYYYYYY/SENSOR/electricitymeter {"electricitymeter":{"timestamp":"2022-06-11T20:38:00Z","energy":{"export":{"cumulative":0.000,"units":"kWh"},"import":{"cumulative":6613.405,"day":13.252,"week":141.710,"month":293.598,"units":"kWh","mpan":"1234","supplier":"ABC ENERGY","price":{"unitrate":0.04998,"standingcharge":0.24030}}},"power":{"value":0.951,"units":"kW"}}}  # noqa: E501
# glow/XXXXXXYYYYYY/SENSOR/gasmeter         {"gasmeter":{"timestamp":"2022-06-11T20:53:52Z","energy":{"export":{"cumulative":0.000,"units":"kWh"},"import":{"cumulative":17940.852,"day":11.128,"week":104.749,"month":217.122,"units":"kWh","mprn":"1234","supplier":"---","price":{"unitrate":0.07320,"standingcharge":0.17850}}},"power":{"value":0.000,"units":"kW"}}}  # noqa: E501


@dataclass(frozen=True, kw_only=True)
class GlowSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor read from a Glow MQTT payload."""

    # The sensor's name before it was translated, without its old "Smart
    # Meter" prefix. The unique ID is made from it, so it must not change.
    unique_id_name: str
    value_fn: Callable[[dict[str, Any]], Any]
    # Keep the previous state when the IHD reports 0
    ignore_zero_values: bool = False
    # Keep the previous state when the IHD reports 0, until a second reading
    # in a row has it. For prices, which can really be 0.
    confirm_zero_values: bool = False
    # Values the IHD reports when it can't read the meter
    error_values: tuple[float, ...] = ()
    # Set for sensors that reset, so last_reset can be reported
    meter_interval: MeterInterval | None = None
    # Set for the gas period volume sensors. When the IHD doesn't report the
    # period's volume in m³, it is worked out from the lifetime volume.
    volume_interval: MeterInterval | None = None
    # Used instead of value_fn by sensors whose value depends on how many
    # days of their meter_interval have passed, called with that number
    days_value_fn: Callable[[dict[str, Any], int], Any] | None = None
    # Set for sensors that follow one of the meter's running totals for a
    # period, the meter's kWh for the day, week or month. A reading that is
    # still the previous period's just after a new one starts counts for the
    # previous period, and a drop to 0 within a period is skipped.
    period_interval: MeterInterval | None = None
    period_kwh_fn: Callable[[dict[str, Any]], Any] | None = None
    # Only made for an entry on a variable tariff
    variable_tariff_only: bool = False


STATE_SENSORS: tuple[GlowSensorEntityDescription, ...] = (
    GlowSensorEntityDescription(
        key="software_version",
        translation_key="software_version",
        unique_id_name="IHD Software Version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda js: js["software"],
    ),
    GlowSensorEntityDescription(
        key="hardware",
        translation_key="hardware",
        unique_id_name="IHD Hardware",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda js: js["hardware"],
    ),
    GlowSensorEntityDescription(
        key="han_status",
        translation_key="han_status",
        unique_id_name="IHD HAN Status",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda js: js["han"]["status"],
    ),
    GlowSensorEntityDescription(
        key="han_rssi",
        translation_key="han_rssi",
        unique_id_name="IHD HAN RSSI",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda js: js["han"]["rssi"],
    ),
    GlowSensorEntityDescription(
        key="han_lqi",
        translation_key="han_lqi",
        unique_id_name="IHD HAN LQI",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda js: js["han"]["lqi"],
    ),
    GlowSensorEntityDescription(
        key="zigbee_version",
        translation_key="zigbee_version",
        unique_id_name="IHD Zigbee Version",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda js: js["zigbee"],
    ),
    GlowSensorEntityDescription(
        key="smets_version",
        translation_key="smets_version",
        unique_id_name="IHD SMETS Version",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda js: js["smetsversion"],
    ),
)

ELECTRICITY_SENSORS: tuple[GlowSensorEntityDescription, ...] = (
    GlowSensorEntityDescription(
        key="electricity_export",
        translation_key="electricity_export",
        unique_id_name="Electricity: Export",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: js["electricitymeter"]["energy"]["export"]["cumulative"],
    ),
    GlowSensorEntityDescription(
        key="electricity_import",
        translation_key="electricity_import",
        unique_id_name="Electricity: Import",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: js["electricitymeter"]["energy"]["import"]["cumulative"],
        ignore_zero_values=True,
    ),
    GlowSensorEntityDescription(
        key="electricity_import_today",
        translation_key="electricity_import_today",
        unique_id_name="Electricity: Import (Today)",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: js["electricitymeter"]["energy"]["import"]["day"],
        period_interval=MeterInterval.DAY,
        period_kwh_fn=lambda js: js["electricitymeter"]["energy"]["import"]["day"],
    ),
    GlowSensorEntityDescription(
        key="electricity_import_week",
        translation_key="electricity_import_week",
        unique_id_name="Electricity: Import (This week)",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: js["electricitymeter"]["energy"]["import"]["week"],
        period_interval=MeterInterval.WEEK,
        period_kwh_fn=lambda js: js["electricitymeter"]["energy"]["import"]["week"],
    ),
    GlowSensorEntityDescription(
        key="electricity_import_month",
        translation_key="electricity_import_month",
        unique_id_name="Electricity: Import (This month)",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: js["electricitymeter"]["energy"]["import"]["month"],
        period_interval=MeterInterval.MONTH,
        period_kwh_fn=lambda js: js["electricitymeter"]["energy"]["import"]["month"],
    ),
    GlowSensorEntityDescription(
        key="electricity_unit_rate",
        translation_key="electricity_unit_rate",
        unique_id_name="Electricity: Import Unit Rate",
        native_unit_of_measurement="GBP/kWh",
        value_fn=lambda js: js["electricitymeter"]["energy"]["import"]["price"][
            "unitrate"
        ],
        confirm_zero_values=True,
    ),
    # The rate the variable tariff's cost sensors price the kWh at, from the
    # unit rate sensor if one is set and the IHD otherwise
    GlowSensorEntityDescription(
        key="electricity_unit_rate_in_use",
        translation_key="electricity_unit_rate_in_use",
        unique_id_name="Electricity: Unit Rate In Use",
        native_unit_of_measurement="GBP/kWh",
        value_fn=lambda js: js["electricitymeter"]["energy"]["import"]["price"][
            "unitrate"
        ],
        confirm_zero_values=True,
        variable_tariff_only=True,
    ),
    GlowSensorEntityDescription(
        key="electricity_standing_charge",
        translation_key="electricity_standing_charge",
        unique_id_name="Electricity: Import Standing Charge",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="GBP",
        value_fn=lambda js: js["electricitymeter"]["energy"]["import"]["price"][
            "standingcharge"
        ],
        confirm_zero_values=True,
    ),
    GlowSensorEntityDescription(
        key="electricity_power",
        translation_key="electricity_power",
        unique_id_name="Electricity: Power",
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda js: js["electricitymeter"]["power"]["value"],
        error_values=(POWER_ERROR_VALUE,),
    ),
    GlowSensorEntityDescription(
        key="electricity_cost_today",
        translation_key="electricity_cost_today",
        unique_id_name="Electricity: Cost (Today)",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="GBP",
        state_class=SensorStateClass.TOTAL,
        meter_interval=MeterInterval.DAY,
        value_fn=lambda js: calculate_cost_today(js["electricitymeter"]),
        period_interval=MeterInterval.DAY,
        period_kwh_fn=lambda js: js["electricitymeter"]["energy"]["import"]["day"],
    ),
    # The IHD reports the week's and month's kWh but not their cost. On a
    # variable tariff they are added up like today's, see
    # GlowVariableElectricityCostSensor.
    GlowSensorEntityDescription(
        key="electricity_cost_week",
        translation_key="electricity_cost_week",
        unique_id_name="Electricity: Cost (This week)",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="GBP",
        state_class=SensorStateClass.TOTAL,
        meter_interval=MeterInterval.WEEK,
        value_fn=lambda _js: None,
        days_value_fn=lambda js, days: calculate_period_cost(
            js["electricitymeter"],
            "week",
            days,
        ),
        period_interval=MeterInterval.WEEK,
        period_kwh_fn=lambda js: js["electricitymeter"]["energy"]["import"]["week"],
    ),
    GlowSensorEntityDescription(
        key="electricity_cost_month",
        translation_key="electricity_cost_month",
        unique_id_name="Electricity: Cost (This month)",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="GBP",
        state_class=SensorStateClass.TOTAL,
        meter_interval=MeterInterval.MONTH,
        value_fn=lambda _js: None,
        days_value_fn=lambda js, days: calculate_period_cost(
            js["electricitymeter"],
            "month",
            days,
        ),
        period_interval=MeterInterval.MONTH,
        period_kwh_fn=lambda js: js["electricitymeter"]["energy"]["import"]["month"],
    ),
    # Changes with every message, so it is off by default to keep it out of
    # the recorder unless it is wanted
    GlowSensorEntityDescription(
        key="electricity_last_reading",
        translation_key="electricity_last_reading",
        unique_id_name="Electricity: Last Reading",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=payload_timestamp,
    ),
)

GAS_SENSORS: tuple[GlowSensorEntityDescription, ...] = (
    GlowSensorEntityDescription(
        key="gas_import",
        translation_key="gas_import",
        unique_id_name="Gas: Import",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: js["gasmeter"]["energy"]["import"]["cumulative"],
        ignore_zero_values=True,
    ),
    GlowSensorEntityDescription(
        key="gas_import_volume",
        translation_key="gas_import_volume",
        unique_id_name="Gas: Import Vol",
        device_class=SensorDeviceClass.GAS,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: gas_volume(js, "cumulativevol", "cumulativevolunits"),
        ignore_zero_values=True,
    ),
    GlowSensorEntityDescription(
        key="gas_import_volume_today",
        translation_key="gas_import_volume_today",
        unique_id_name="Gas: Import Vol (Today)",
        device_class=SensorDeviceClass.GAS,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: gas_volume(js, "dayvol", "dayweekmonthvolunits"),
        volume_interval=MeterInterval.DAY,
    ),
    GlowSensorEntityDescription(
        key="gas_import_volume_week",
        translation_key="gas_import_volume_week",
        unique_id_name="Gas: Import Vol (This week)",
        device_class=SensorDeviceClass.GAS,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: gas_volume(js, "weekvol", "dayweekmonthvolunits"),
        volume_interval=MeterInterval.WEEK,
    ),
    GlowSensorEntityDescription(
        key="gas_import_volume_month",
        translation_key="gas_import_volume_month",
        unique_id_name="Gas: Import Vol (This month)",
        device_class=SensorDeviceClass.GAS,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: gas_volume(js, "monthvol", "dayweekmonthvolunits"),
        volume_interval=MeterInterval.MONTH,
    ),
    GlowSensorEntityDescription(
        key="gas_import_today",
        translation_key="gas_import_today",
        unique_id_name="Gas: Import (Today)",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: js["gasmeter"]["energy"]["import"]["day"],
        period_interval=MeterInterval.DAY,
        period_kwh_fn=lambda js: js["gasmeter"]["energy"]["import"]["day"],
    ),
    GlowSensorEntityDescription(
        key="gas_import_week",
        translation_key="gas_import_week",
        unique_id_name="Gas: Import (This week)",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: js["gasmeter"]["energy"]["import"]["week"],
        period_interval=MeterInterval.WEEK,
        period_kwh_fn=lambda js: js["gasmeter"]["energy"]["import"]["week"],
    ),
    GlowSensorEntityDescription(
        key="gas_import_month",
        translation_key="gas_import_month",
        unique_id_name="Gas: Import (This month)",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda js: js["gasmeter"]["energy"]["import"]["month"],
        period_interval=MeterInterval.MONTH,
        period_kwh_fn=lambda js: js["gasmeter"]["energy"]["import"]["month"],
    ),
    GlowSensorEntityDescription(
        key="gas_unit_rate",
        translation_key="gas_unit_rate",
        unique_id_name="Gas: Import Unit Rate",
        native_unit_of_measurement="GBP/kWh",
        value_fn=lambda js: js["gasmeter"]["energy"]["import"]["price"]["unitrate"],
        confirm_zero_values=True,
    ),
    GlowSensorEntityDescription(
        key="gas_standing_charge",
        translation_key="gas_standing_charge",
        unique_id_name="Gas: Import Standing Charge",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="GBP",
        value_fn=lambda js: js["gasmeter"]["energy"]["import"]["price"][
            "standingcharge"
        ],
        confirm_zero_values=True,
    ),
    # The "Smart Meter Gas: Power" sensor was removed in June 2022, IHD
    # software update 1.8.13 stopped publishing the gas power value
    GlowSensorEntityDescription(
        key="gas_cost_today",
        translation_key="gas_cost_today",
        unique_id_name="Gas: Cost (Today)",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="GBP",
        state_class=SensorStateClass.TOTAL,
        meter_interval=MeterInterval.DAY,
        value_fn=lambda js: calculate_cost_today(js["gasmeter"]),
        period_interval=MeterInterval.DAY,
        period_kwh_fn=lambda js: js["gasmeter"]["energy"]["import"]["day"],
    ),
    GlowSensorEntityDescription(
        key="gas_cost_week",
        translation_key="gas_cost_week",
        unique_id_name="Gas: Cost (This week)",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="GBP",
        state_class=SensorStateClass.TOTAL,
        meter_interval=MeterInterval.WEEK,
        value_fn=lambda _js: None,
        days_value_fn=lambda js, days: calculate_period_cost(
            js["gasmeter"],
            "week",
            days,
        ),
        period_interval=MeterInterval.WEEK,
        period_kwh_fn=lambda js: js["gasmeter"]["energy"]["import"]["week"],
    ),
    GlowSensorEntityDescription(
        key="gas_cost_month",
        translation_key="gas_cost_month",
        unique_id_name="Gas: Cost (This month)",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="GBP",
        state_class=SensorStateClass.TOTAL,
        meter_interval=MeterInterval.MONTH,
        value_fn=lambda _js: None,
        days_value_fn=lambda js, days: calculate_period_cost(
            js["gasmeter"],
            "month",
            days,
        ),
        period_interval=MeterInterval.MONTH,
        period_kwh_fn=lambda js: js["gasmeter"]["energy"]["import"]["month"],
    ),
    # Shows how old the gas readings are, gas meters report less often
    GlowSensorEntityDescription(
        key="gas_last_reading",
        translation_key="gas_last_reading",
        unique_id_name="Gas: Last Reading",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=payload_timestamp,
    ),
)


DESCRIPTIONS_BY_KIND: dict[TopicKind, tuple[GlowSensorEntityDescription, ...]] = {
    TopicKind.STATE: STATE_SENSORS,
    TopicKind.ELECTRICITY_METER: ELECTRICITY_SENSORS,
    TopicKind.GAS_METER: GAS_SENSORS,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GlowConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Glow sensors, adding each device's when it first publishes."""
    # Raised by earlier versions, which removed the week's and month's
    # electricity cost sensors on a variable tariff. They are made again now.
    ir.async_delete_issue(hass, DOMAIN, period_costs_removed_issue_id(entry.entry_id))
    _async_remove_other_devices(hass, entry)
    handler = GlowMessageHandler(hass, entry, async_add_entities)
    # Subscribe to one device's topics when one is set, otherwise to all
    entry.async_on_unload(
        await mqtt.async_subscribe(
            hass,
            handler.topic,
            handler.async_message_received,
            qos=1,
        ),
    )
    # Cancelled when Home Assistant stops, as well as on unload
    entry.async_on_unload(
        async_track_time_interval(
            hass,
            handler.async_check_availability,
            AVAILABILITY_CHECK_INTERVAL,
            cancel_on_shutdown=True,
        ),
    )


@callback
def _async_remove_other_devices(hass: HomeAssistant, entry: GlowConfigEntry) -> None:
    """Remove the devices an entry for one device no longer reads.

    They are left behind when Reconfigure changes the entry's device ID.
    Their sensors are removed with them.
    """
    device_id = entry.runtime_data.device_id
    if device_id == DEFAULT_DEVICE_ID:
        return
    connection = (dr.CONNECTION_NETWORK_MAC, dr.format_mac(device_id))
    device_registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id):
        if connection not in device.connections:
            _LOGGER.info(
                "Removing device %s, %s no longer reads its messages",
                device.name,
                entry.title,
            )
            device_registry.async_update_device(
                device.id,
                remove_config_entry_id=entry.entry_id,
            )


# The electricity cost sensors, which add up the cost as the unit rate
# changes on a variable tariff, and the period kWh field each is for
ELECTRICITY_COST_FIELDS: Final = {
    "electricity_cost_today": "day",
    "electricity_cost_week": "week",
    "electricity_cost_month": "month",
}


class GlowMessageHandler:
    """Create and update the sensors of the Glow devices an entry hears from."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GlowConfigEntry,
        async_add_entities: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Initialise the handler."""
        self._hass = hass
        self._entry = entry
        self._settings = entry.runtime_data
        self._async_add_entities = async_add_entities
        self.topic = subscription_topic(
            self._settings.topic_prefix,
            self._settings.device_id,
        )
        # The time zone each kind of message's resets are reported in
        self._time_zones: dict[TopicKind, tzinfo | None] = {
            TopicKind.STATE: None,
            TopicKind.ELECTRICITY_METER: self._settings.time_zone_electricity,
            TopicKind.GAS_METER: self._settings.time_zone_gas,
        }
        # The sensors of each device found so far, by the kind of message
        # that updates them. Each kind's are made when its first message
        # arrives, so a home without gas gets no gas sensors.
        self._sensors: dict[str, dict[TopicKind, list[GlowSensor]]] = {}
        # The topics whose last payload couldn't be read, so a device that
        # keeps sending bad payloads is logged once rather than every time
        self._bad_payload_topics: set[str] = set()
        # When the entry was set up, to raise a repair issue if nothing has
        # been heard from by AVAILABILITY_TIMEOUT later
        self._set_up_at = dt_util.utcnow()
        self._nothing_heard_checked = False
        self._unit_rate_reader = (
            UnitRateReader(hass, entity_id)
            if (entity_id := self._settings.electricity_unit_rate_entity)
            else None
        )

    @callback
    def _async_add_device(self, message: GlowMessage) -> GlowDeviceState:
        """Add a newly found device, or one deleted since it was found."""
        device_id = message.device_id
        _LOGGER.debug("New Glow device found: %s", device_id)
        device_state = GlowDeviceState(
            # Entries made before setup asked for a name keep the old one
            name=self._settings.name or f"{DEFAULT_NAME} {device_id}",
            named=self._settings.name is not None,
            last_seen=dt_util.utcnow(),
            payloads={message.kind: message.payload},
        )
        self._settings.devices[device_id] = device_state
        # The sensors of a deleted device were removed with it
        self._sensors[device_id] = {}
        # Hearing from a device means the topic settings are right
        ir.async_delete_issue(
            self._hass,
            DOMAIN,
            no_messages_issue_id(self._entry.entry_id),
        )
        return device_state

    @callback
    def _async_add_sensors(
        self,
        device_id: str,
        kind: TopicKind,
        device_state: GlowDeviceState,
    ) -> list[GlowSensor]:
        """Add the sensors a kind of message updates, on its first message."""
        variable = (
            self._settings.electricity_tariff_type == ELECTRICITY_TARIFF_TYPE_VARIABLE
        )
        sensors = [
            self._create_sensor(device_id, description, kind, device_state)
            for description in DESCRIPTIONS_BY_KIND[kind]
            if variable or not description.variable_tariff_only
        ]
        self._async_add_entities(sensors)
        self._sensors[device_id][kind] = sensors
        return sensors

    def _create_sensor(
        self,
        device_id: str,
        description: GlowSensorEntityDescription,
        kind: TopicKind,
        device_state: GlowDeviceState,
    ) -> GlowSensor:
        """Create the sensor for a description and the entry's tariff."""
        time_zone = self._time_zones[kind]
        if description.volume_interval is not None:
            return GlowPeriodVolumeSensor(
                device_id,
                description,
                time_zone,
                device_state,
            )
        if description.variable_tariff_only:
            return GlowUnitRateInUseSensor(
                device_id,
                description,
                time_zone,
                device_state,
                unit_rate_reader=self._unit_rate_reader,
            )
        if (field := ELECTRICITY_COST_FIELDS.get(description.key)) is not None:
            if (
                self._settings.electricity_tariff_type
                == ELECTRICITY_TARIFF_TYPE_VARIABLE
            ):
                return GlowVariableElectricityCostSensor(
                    device_id,
                    description,
                    time_zone,
                    device_state,
                    field=field,
                    unit_rate_reader=self._unit_rate_reader,
                )
            return GlowFixedElectricityCostSensor(
                device_id,
                description,
                time_zone,
                device_state,
            )
        return GlowSensor(device_id, description, time_zone, device_state)

    @callback
    def _async_write_device_sensors(self, device_id: str) -> None:
        """Write the state of every sensor of a device."""
        for kind_sensors in self._sensors[device_id].values():
            for sensor in kind_sensors:
                sensor.async_write_state_if_added()

    @callback
    def _async_update_device_versions(self, message: GlowMessage) -> None:
        """Show a device's software and hardware versions on its device page."""
        software, hardware = device_versions(message.payload)
        device_registry = dr.async_get(self._hass)
        # Looked up by the entry's devices. async_get_device is deprecated, and
        # async_get_device_by_connection is newer than the oldest Home
        # Assistant version supported.
        connection = (dr.CONNECTION_NETWORK_MAC, dr.format_mac(message.device_id))
        device = next(
            (
                device
                for device in dr.async_entries_for_config_entry(
                    device_registry,
                    self._entry.entry_id,
                )
                if connection in device.connections
            ),
            None,
        )
        if device is None:
            # Not registered yet, the sensors' device info will set them
            return
        if (device.sw_version, device.hw_version) != (software, hardware):
            device_registry.async_update_device(
                device.id,
                sw_version=software,
                hw_version=hardware,
            )

    @callback
    def async_message_received(self, mqtt_message: ReceiveMessage) -> None:
        """Update a device's sensors from an MQTT message."""
        settings = self._settings
        topic = mqtt_message.topic
        glow_topic = parse_topic(settings.topic_prefix, topic)
        if glow_topic is None:
            # Not a Glow device's topic, as their IDs are MAC addresses
            _LOGGER.debug("Ignored message on %s, it is not a Glow topic", topic)
            return
        # The subscription only covers this device, but a broker or a
        # retained message from before a Reconfigure could still send others
        if settings.device_id not in (DEFAULT_DEVICE_ID, glow_topic.device_id):
            return
        message = parse_message(settings.topic_prefix, topic, mqtt_message.payload)
        if message is None:
            self._async_log_bad_payload(topic, mqtt_message.payload)
            return
        if topic in self._bad_payload_topics:
            self._bad_payload_topics.discard(topic)
            _LOGGER.info("Messages on %s can be read again", topic)

        _LOGGER.debug(
            "Received message on %s: %s",
            mqtt_message.topic,
            mqtt_message.payload,
        )
        device_id = message.device_id
        if (device_state := settings.devices.get(device_id)) is None:
            device_state = self._async_add_device(message)
        device_state.last_seen = dt_util.utcnow()
        device_state.payloads[message.kind] = message.payload
        if message.kind is TopicKind.STATE:
            self._async_update_device_versions(message)
        if device_state.silent_issue_raised:
            device_state.silent_issue_raised = False
            ir.async_delete_issue(
                self._hass,
                DOMAIN,
                device_silent_issue_id(self._entry.entry_id, device_id),
            )
        if not device_state.available:
            _LOGGER.info("Glow device %s is publishing again", device_id)
            device_state.available = True
            self._async_write_device_sensors(device_id)
        if (sensors := self._sensors[device_id].get(message.kind)) is None:
            sensors = self._async_add_sensors(device_id, message.kind, device_state)
        for sensor in sensors:
            sensor.async_process_message(message)

    @callback
    def _async_log_bad_payload(self, topic: str, payload: Any) -> None:
        """Log a payload that isn't a JSON object, once until one is read."""
        if topic in self._bad_payload_topics:
            _LOGGER.debug("Ignored another unreadable payload on %s", topic)
            return
        self._bad_payload_topics.add(topic)
        _LOGGER.warning(
            "Ignored a message on %s, its payload isn't a JSON object: %.100r."
            " Further unreadable messages on this topic are logged at debug"
            " level until a readable one arrives",
            topic,
            payload,
        )

    @callback
    def async_check_availability(self, now: datetime) -> None:
        """Mark the sensors of devices that have stopped publishing unavailable.

        Repair issues are raised for devices silent for hours, and for an
        entry that hasn't heard from any device since it was set up.
        """
        if (
            not self._nothing_heard_checked
            and now - self._set_up_at >= AVAILABILITY_TIMEOUT
        ):
            self._nothing_heard_checked = True
            self._async_raise_issue_if_nothing_heard()
        for device_id, device_state in self._settings.devices.items():
            if (
                device_state.available
                and now - device_state.last_seen > AVAILABILITY_TIMEOUT
            ):
                _LOGGER.info(
                    "Glow device %s hasn't published for %s, its sensors are"
                    " unavailable until it does",
                    device_id,
                    AVAILABILITY_TIMEOUT,
                )
                device_state.available = False
                self._async_write_device_sensors(device_id)
            if (
                not device_state.silent_issue_raised
                and now - device_state.last_seen > DEVICE_SILENT_ISSUE_AFTER
            ):
                self._async_raise_silent_issue(device_id, device_state)

    @callback
    def _async_raise_silent_issue(
        self,
        device_id: str,
        device_state: GlowDeviceState,
    ) -> None:
        """Raise a repair issue for a device that has stopped publishing."""
        device_state.silent_issue_raised = True
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            device_silent_issue_id(self._entry.entry_id, device_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="device_silent",
            translation_placeholders={
                "name": device_state.name,
                "device_id": device_id,
                "title": self._entry.title,
                "hours": str(int(DEVICE_SILENT_ISSUE_AFTER.total_seconds() // 3600)),
            },
        )

    @callback
    def _async_raise_issue_if_nothing_heard(self) -> None:
        """Raise a repair issue if no device has published since setup."""
        if self._settings.devices:
            return
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            no_messages_issue_id(self._entry.entry_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="no_messages",
            translation_placeholders={
                "title": self._entry.title,
                "topic": self.topic,
                "minutes": str(int(AVAILABILITY_TIMEOUT.total_seconds() // 60)),
            },
        )


class GlowSensor(GlowEntity, SensorEntity):
    """A sensor of a Glow device."""

    entity_description: GlowSensorEntityDescription

    def __init__(
        self,
        device_id: str,
        description: GlowSensorEntityDescription,
        time_zone: tzinfo | None,
        device_state: GlowDeviceState,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(
            device_id,
            description,
            description.unique_id_name,
            device_state,
        )
        self._time_zone = time_zone
        self._attr_native_value = None
        # Whether a message has updated the sensor yet. Until one has, the
        # sensor has no reading and is unavailable rather than unknown, so
        # helpers like Utility Meter don't warn about an invalid state while
        # they wait for, say, the first gas message after a restart.
        self._has_reading = False
        # Whether an unusable value has been logged since the last good one
        self._invalid_value_logged = False
        self._numeric = bool(
            description.native_unit_of_measurement
            or description.state_class
            or (
                description.device_class is not None
                and description.device_class is not SensorDeviceClass.TIMESTAMP
            ),
        )
        # Which period the meter's running total is for, for sensors that
        # follow one
        self._meter_period = MeterPeriod()
        self._zero_filter = ZeroFilter()
        if description.meter_interval is not None:
            self._attr_last_reset = None

    @property
    def available(self) -> bool:
        """Return whether the device is publishing and has sent this reading."""
        return super().available and self._has_reading

    def _validated(self, value: Any) -> Any:
        """Return a value if it can be the state, otherwise None.

        An unusable value is logged as a warning once, then at debug level
        until a usable one arrives, so a device that keeps sending it doesn't
        fill the log.
        """
        try:
            value = validate_state_value(
                value,
                numeric=self._numeric,
                timestamp=(
                    self.entity_description.device_class is SensorDeviceClass.TIMESTAMP
                ),
            )
        except InvalidValueError as err:
            if self._invalid_value_logged:
                _LOGGER.debug("Unusable value for %s: %s", self.unique_id, err)
            else:
                self._invalid_value_logged = True
                _LOGGER.warning(
                    "Unusable value for %s: %s. Its state is unknown until a"
                    " usable value arrives, and further unusable values are"
                    " logged at debug level",
                    self.unique_id,
                    err,
                )
            return None
        if value is not None and self._invalid_value_logged:
            self._invalid_value_logged = False
            _LOGGER.info("Usable values for %s again", self.unique_id)
        return value

    def _read_value(
        self,
        message: GlowMessage,
        counts_at: datetime | None = None,
    ) -> Any:
        """Return the sensor's value from a message, or None if it has none.

        counts_at is the time the reading counts as taken at, for sensors
        whose value depends on how many days of their interval have passed.
        """
        description = self.entity_description
        try:
            if description.days_value_fn is None:
                return description.value_fn(message.payload)
            if (
                description.meter_interval is None
                or self._time_zone is None
                or counts_at is None
            ):
                return None
            return description.days_value_fn(
                message.payload,
                days_into_interval(
                    counts_at,
                    self._time_zone,
                    description.meter_interval,
                ),
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError) as err:
            # A field this sensor depends on is missing or null in the payload
            # (e.g. no tariff data from the supplier). Report the state as
            # unknown instead of raising, so the other sensors of the same
            # topic are still updated.
            _LOGGER.debug(
                "Unable to read value for %s from payload (%r), state unknown",
                self.unique_id,
                err,
            )
            return None

    def _period_reading(
        self,
        message: GlowMessage,
        reading_time: datetime,
    ) -> tuple[bool, PeriodReading | None]:
        """Return whether to use a message, and which period it is for.

        The period is None when the sensor doesn't follow a running total,
        or the message has no usable one.
        """
        description = self.entity_description
        interval = description.period_interval
        if (
            interval is None
            or description.period_kwh_fn is None
            or self._time_zone is None
        ):
            return True, None
        try:
            kwh = validate_state_value(
                description.period_kwh_fn(message.payload),
                numeric=True,
                timestamp=False,
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return True, None
        if kwh is None:
            return True, None
        reading = self._meter_period.update(
            reading_time,
            determine_last_reset(reading_time, self._time_zone, interval),
            float(kwh),
        )
        if reading is None:
            _LOGGER.debug(
                "Ignored a reading for %s, it is late or a 0 the IHD sends"
                " when it can't read the meter",
                self.unique_id,
            )
            return False, None
        return True, reading

    @callback
    def _async_set_value(self, value: Any) -> None:
        """Set the sensor's state from a reading."""
        self._attr_native_value = self._validated(value)
        self._has_reading = True
        self.async_write_state_if_added()

    @callback
    def async_process_message(self, message: GlowMessage) -> None:
        """Update the sensor from a Glow message."""
        description = self.entity_description
        # A reading without a time is taken to be from when it arrived
        reading_time = message.timestamp or dt_util.utcnow()
        use_message, period_reading = self._period_reading(message, reading_time)
        if not use_message:
            return
        counts_at = reading_time
        if (
            period_reading is not None
            and self._time_zone is not None
            and description.meter_interval is not None
        ):
            counts_at = period_reading_time(
                period_reading,
                self._time_zone,
                description.meter_interval,
            )
        value = self._read_value(message, counts_at)

        if description.ignore_zero_values and value == 0:
            _LOGGER.debug("Ignored value of 0 for %s", self.unique_id)
            return
        if description.confirm_zero_values and not self._zero_filter.accept(value):
            _LOGGER.debug(
                "Ignored value of 0 for %s until the next reading confirms it",
                self.unique_id,
            )
            return
        if value in description.error_values:
            _LOGGER.debug(
                "Received error value %s for %s, state unknown",
                value,
                self.unique_id,
            )
            value = None

        if description.meter_interval is not None and self._time_zone is not None:
            self._attr_last_reset = (
                period_reading.period_start
                if period_reading is not None
                else determine_last_reset(
                    reading_time,
                    self._time_zone,
                    description.meter_interval,
                )
            )

        self._async_set_value(value)


class GlowRestoringSensor(GlowSensor, RestoreEntity):
    """A sensor that keeps state of its own across restarts.

    Messages arrive before the stored state is read when the sensor is
    added, so the latest one is kept until then.
    """

    def __init__(
        self,
        device_id: str,
        description: GlowSensorEntityDescription,
        time_zone: tzinfo | None,
        device_state: GlowDeviceState,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(device_id, description, time_zone, device_state)
        self._restored = False
        self._pending_message: GlowMessage | None = None

    def _restore(self, data: dict[str, Any]) -> None:
        """Read the state stored before a restart."""
        raise NotImplementedError

    @callback
    def _async_handle_message(self, message: GlowMessage) -> None:
        """Update the sensor from a message, once the stored state is read."""
        raise NotImplementedError

    async def async_added_to_hass(self) -> None:
        """Read the stored state, then any message that came before it."""
        await super().async_added_to_hass()
        if (data := await self.async_get_last_extra_data()) is not None:
            self._restore(data.as_dict())
        self._restored = True
        if (message := self._pending_message) is not None:
            self._pending_message = None
            self._async_handle_message(message)

    @callback
    def async_process_message(self, message: GlowMessage) -> None:
        """Update the sensor from a Glow message."""
        if not self._restored:
            self._pending_message = message
            return
        self._async_handle_message(message)


class GlowPeriodVolumeSensor(GlowRestoringSensor):
    """A gas volume for the day, week or month.

    The IHD's own figure is used when it is in m³. Some IHDs report it in kWh
    instead, then it is worked out from the lifetime volume, which is in m³.
    The lifetime reading at the start of the period is stored across
    restarts.
    """

    def __init__(
        self,
        device_id: str,
        description: GlowSensorEntityDescription,
        time_zone: tzinfo | None,
        device_state: GlowDeviceState,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(device_id, description, time_zone, device_state)
        self._period_volume = PeriodVolume()

    def _restore(self, data: dict[str, Any]) -> None:
        """Read the stored period."""
        self._period_volume = PeriodVolume.from_dict(data)

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Return the period's start reading, to store across restarts."""
        return RestoredExtraData(self._period_volume.as_dict())

    def _lifetime_volume(self, message: GlowMessage) -> float | None:
        """Return the lifetime volume in m³, or None if there is no usable one."""
        try:
            value = validate_state_value(
                gas_volume(message.payload, "cumulativevol", "cumulativevolunits"),
                numeric=True,
                timestamp=False,
            )
        except (
            AttributeError,
            IndexError,
            KeyError,
            TypeError,
            ValueError,
        ):
            return None
        if value is None or float(value) <= 0:
            # 0 is what the IHD sends when it can't read the meter
            return None
        return float(value)

    @callback
    def _async_handle_message(self, message: GlowMessage) -> None:
        """Update the sensor from a Glow message."""
        interval = self.entity_description.volume_interval
        if TYPE_CHECKING:
            assert interval is not None
        calculated = None
        volume = self._lifetime_volume(message)
        if volume is not None and self._time_zone is not None:
            reading_time = message.timestamp or dt_util.utcnow()
            calculated = self._period_volume.update(
                reading_time,
                volume,
                determine_last_reset(reading_time, self._time_zone, interval),
            )
            if calculated is None:
                _LOGGER.debug(
                    "Ignored a reading for %s older than the latest one",
                    self.unique_id,
                )
                return
        # The calculation is kept up to date even when the IHD's own figure
        # is used, so it can take over if the IHD stops sending it in m³
        if (value := self._read_value(message)) is None:
            value = calculated
        self._async_set_value(value)


class GlowFixedElectricityCostSensor(GlowSensor, RestoreEntity):
    """An electricity cost for a fixed tariff.

    Nothing is restored. Its stored state, which has no extra data, replaces
    the running cost a variable tariff stored, so changing back to variable
    later doesn't count on from a cost that is out of date. The usage in
    between would otherwise be priced at the rate before the change.
    """


class UnitRateReader:
    """Reads the unit rate from the sensor an entry is set to read it from.

    Shared by the electricity cost sensors, so a sensor that can't be read
    is logged once rather than by each of them.
    """

    def __init__(self, hass: HomeAssistant, entity_id: str) -> None:
        """Initialise the reader."""
        self._hass = hass
        self.entity_id = entity_id
        # Whether an unusable unit rate sensor has been logged since it was
        # last usable
        self._bad_rate_entity_logged = False

    def current_rate(self) -> float | None:
        """Return the sensor's rate, or None if it can't be used."""
        return self.rate(self._hass.states.get(self.entity_id))

    def rate(self, state: State | None) -> float | None:
        """Return a state's unit rate, or None if it can't be used.

        A state or unit that can't be used is logged as a warning once, until
        the sensor can be used again.
        """
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            # Usual while it starts up, so only logged at debug level
            _LOGGER.debug("%s has no unit rate, the IHD's is used", self.entity_id)
            return None
        try:
            rate = unit_rate_from_state(
                state.state,
                state.attributes.get(ATTR_UNIT_OF_MEASUREMENT),
            )
        except ValueError as err:
            if not self._bad_rate_entity_logged:
                self._bad_rate_entity_logged = True
                _LOGGER.warning(
                    "Can't read the unit rate from %s: %s. The IHD's unit rate"
                    " is used until it can be read",
                    self.entity_id,
                    err,
                )
            return None
        if self._bad_rate_entity_logged:
            self._bad_rate_entity_logged = False
            _LOGGER.info("Reading the unit rate from %s again", self.entity_id)
        return rate


class GlowUnitRateInUseSensor(GlowSensor):
    """The unit rate the electricity cost sensors use on a variable tariff.

    That is the unit rate sensor's rate when one is set and can be read, and
    the IHD's otherwise. The source attribute says which.
    """

    def __init__(
        self,
        device_id: str,
        description: GlowSensorEntityDescription,
        time_zone: tzinfo | None,
        device_state: GlowDeviceState,
        *,
        unit_rate_reader: UnitRateReader | None = None,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(device_id, description, time_zone, device_state)
        self._unit_rate_reader = unit_rate_reader
        # The IHD's latest unit rate, used while the sensor's can't be
        self._ihd_rate: Any = None
        self._base_attributes = dict(self._attr_extra_state_attributes or {})

    async def async_added_to_hass(self) -> None:
        """Follow the unit rate sensor's changes."""
        await super().async_added_to_hass()
        if self._unit_rate_reader is not None:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    self._unit_rate_reader.entity_id,
                    self._async_unit_rate_changed,
                ),
            )

    @callback
    def _async_unit_rate_changed(
        self,
        _event: Event[EventStateChangedData],
    ) -> None:
        """Update the rate when the unit rate sensor changes."""
        if self._has_reading:
            self._async_update_rate()

    @callback
    def async_process_message(self, message: GlowMessage) -> None:
        """Note the IHD's unit rate, then update the rate in use."""
        value = self._read_value(message)
        if self._zero_filter.accept(value):
            self._ihd_rate = value
        else:
            _LOGGER.debug(
                "Ignored value of 0 for %s until the next reading confirms it",
                self.unique_id,
            )
        self._async_update_rate()

    @callback
    def _async_update_rate(self) -> None:
        """Set the state to the unit rate sensor's rate, or else the IHD's."""
        rate: Any = None
        source = RATE_SOURCE_IHD
        if self._unit_rate_reader is not None:
            rate = self._unit_rate_reader.current_rate()
            if rate is not None:
                source = self._unit_rate_reader.entity_id
        if rate is None:
            rate = self._ihd_rate
        self._attr_extra_state_attributes = {
            **self._base_attributes,
            ATTR_RATE_SOURCE: source,
        }
        self._async_set_value(rate)


class GlowVariableElectricityCostSensor(GlowRestoringSensor):
    """An electricity cost added up across changes in the unit rate.

    Used instead of the usual cost sensors for a variable tariff. The cost so
    far is stored across restarts.
    """

    def __init__(  # noqa: PLR0913
        self,
        device_id: str,
        description: GlowSensorEntityDescription,
        time_zone: tzinfo | None,
        device_state: GlowDeviceState,
        *,
        field: str,
        unit_rate_reader: UnitRateReader | None = None,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(device_id, description, time_zone, device_state)
        self._field = field
        self._period_cost = VariablePeriodCost()
        # Reads the unit rate from a sensor instead of the IHD, if one is set
        self._unit_rate_reader = unit_rate_reader
        # The sensor's changes since the latest reading, to share the usage
        # between the rates by time
        self._rate_changes: list[tuple[datetime, float]] = []

    def _restore(self, data: dict[str, Any]) -> None:
        """Read the stored cost."""
        self._period_cost = VariablePeriodCost.from_dict(data)

    async def async_added_to_hass(self) -> None:
        """Follow the unit rate sensor's changes, then read the stored cost."""
        if self._unit_rate_reader is not None:
            self.async_on_remove(
                async_track_state_change_event(
                    self.hass,
                    self._unit_rate_reader.entity_id,
                    self._async_unit_rate_changed,
                ),
            )
        await super().async_added_to_hass()

    @callback
    def _async_unit_rate_changed(
        self,
        event: Event[EventStateChangedData],
    ) -> None:
        """Note a change in the unit rate sensor's rate."""
        new_state = event.data["new_state"]
        if (
            self._unit_rate_reader is None
            or new_state is None
            or (rate := self._unit_rate_reader.rate(new_state)) is None
        ):
            return
        self._rate_changes.append((new_state.last_changed, rate))

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Return the period's cost so far, to store across restarts."""
        return RestoredExtraData(self._period_cost.as_dict())

    def _entity_unit_rate(self) -> float | None:
        """Return the unit rate sensor's rate, or None to use the IHD's.

        The IHD's rate is used while the sensor is unavailable.
        """
        if self._unit_rate_reader is None:
            return None
        return self._unit_rate_reader.current_rate()

    @callback
    def _async_handle_message(self, message: GlowMessage) -> None:
        """Update the sensor from a Glow message."""
        interval = self.entity_description.meter_interval
        if self._time_zone is None or interval is None:
            return
        # A reading without a time is taken to be from when it arrived
        reading_time = message.timestamp or dt_util.utcnow()
        try:
            kwh, unit_rate, standing_charge = electricity_period_reading(
                message.payload,
                self._field,
            )
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            _LOGGER.debug(
                "Unable to read value for %s from payload (%r), state unknown",
                self.unique_id,
                err,
            )
            self._async_set_value(None)
            return
        rate_changes, self._rate_changes = self._rate_changes, []
        if (entity_rate := self._entity_unit_rate()) is not None:
            unit_rate = entity_rate
        else:
            # The changes can't be used without the sensor's current rate
            rate_changes = []
        if not self._period_cost.has_price(unit_rate):
            # No tariff data from the supplier
            self._async_set_value(None)
            return
        cost = self._period_cost.update(
            reading_time,
            determine_last_reset(reading_time, self._time_zone, interval),
            kwh,
            unit_rate,
            standing_charge,
            meter_time_zone=self._time_zone,
            meter_interval=interval,
            trust_zero_rate=entity_rate is not None,
            rate_changes=rate_changes,
        )
        if cost is None:
            _LOGGER.debug(
                "Ignored a reading for %s, it is late or a 0 the IHD sends"
                " when it can't read the meter",
                self.unique_id,
            )
            return
        self._attr_last_reset = self._period_cost.last_reset
        self._async_set_value(cost)
