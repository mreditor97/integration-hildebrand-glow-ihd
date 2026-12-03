"""Constants for the Home Assistant Hildebrand Glow IHD Integration."""

from datetime import timedelta
from enum import StrEnum
from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "hildebrand_glow_ihd"
# Keep in step with "homeassistant" in hacs.json
MIN_HA_VERSION: Final = "2026.4.0"

PLATFORMS: Final = [Platform.SENSOR]

CONF_TIME_ZONE_ELECTRICITY: Final = "time_zone_electricity"
CONF_TIME_ZONE_GAS: Final = "time_zone_gas"
CONF_TOPIC_PREFIX: Final = "topic_prefix"
CONF_ELECTRICITY_TARIFF_TYPE: Final = "electricity_tariff_type"
# A sensor to read a variable tariff's unit rate from, instead of the IHD
CONF_ELECTRICITY_UNIT_RATE_ENTITY: Final = "electricity_unit_rate_entity"

# A fixed tariff's unit rate stays the same all day, a variable tariff's can
# change during the day
ELECTRICITY_TARIFF_TYPE_FIXED: Final = "fixed"
ELECTRICITY_TARIFF_TYPE_VARIABLE: Final = "variable"
ELECTRICITY_TARIFF_TYPES: Final = (
    ELECTRICITY_TARIFF_TYPE_FIXED,
    ELECTRICITY_TARIFF_TYPE_VARIABLE,
)
DEFAULT_ELECTRICITY_TARIFF_TYPE: Final = ELECTRICITY_TARIFF_TYPE_FIXED
# Where the unit rate in use comes from: the unit rate sensor's entity ID,
# or RATE_SOURCE_IHD
ATTR_RATE_SOURCE: Final = "source"
RATE_SOURCE_IHD: Final = "ihd"

DEFAULT_TITLE: Final = "Hildebrand Glow IHD"
# The name devices get by default. New entity IDs start with it.
DEFAULT_NAME: Final = "Glow"

MANUFACTURER: Final = "Hildebrand Technology Limited"
MODEL: Final = "Glow IHD"

# "+" matches every device
DEFAULT_DEVICE_ID: Final = "+"
DEFAULT_TOPIC_PREFIX: Final = "glow"

# A device's sensors become unavailable when it hasn't published anything for
# this long. Any message counts, because gas readings can be much less frequent
# than electricity readings.
AVAILABILITY_TIMEOUT: Final = timedelta(minutes=15)
# How often to check whether devices have stopped publishing
AVAILABILITY_CHECK_INTERVAL: Final = timedelta(minutes=1)
# A repair issue is raised for a device that hasn't published for this long,
# as it has most likely lost power or its connection to the broker
DEVICE_SILENT_ISSUE_AFTER: Final = timedelta(hours=6)

# The IHD reports this power value when it can't read the meter
POWER_ERROR_VALUE: Final = -8388.608

# Units the IHD uses for gas volume readings in cubic metres
GAS_VOLUME_UNITS: Final = frozenset({"m3", "m³", "m^3"})


class TopicKind(StrEnum):
    """The kinds of message a Glow device publishes, by the end of the topic.

    The topics are:
      <prefix>/<device id>/STATE
      <prefix>/<device id>/SENSOR/electricitymeter
      <prefix>/<device id>/SENSOR/gasmeter
    """

    STATE = "STATE"
    ELECTRICITY_METER = "electricitymeter"
    GAS_METER = "gasmeter"


class MeterInterval(StrEnum):
    """Intervals that a meter's running totals reset on."""

    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"
