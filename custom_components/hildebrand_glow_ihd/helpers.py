"""Helpers for the Home Assistant Hildebrand Glow IHD Integration.

These read the MQTT topics and payloads a Glow device publishes, and
calculate values from its meter readings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from math import isfinite
from typing import TYPE_CHECKING, Any, Final

from homeassistant.const import MAX_LENGTH_STATE_STATE
from homeassistant.util.json import json_loads_object

from .const import (
    DEFAULT_DEVICE_ID,
    DEFAULT_TITLE,
    DEFAULT_TOPIC_PREFIX,
    GAS_VOLUME_UNITS,
    MeterInterval,
    TopicKind,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def entry_title(device_id: str | None) -> str:
    """Return the config entry title for a configured device ID."""
    device_id = (device_id or "").strip()
    if not device_id or device_id == DEFAULT_DEVICE_ID:
        return DEFAULT_TITLE
    return f"{DEFAULT_TITLE} ({device_id})"


def no_messages_issue_id(entry_id: str) -> str:
    """Return the ID of the repair issue raised when an entry hears nothing."""
    return f"no_messages_{entry_id}"


def device_silent_issue_id(entry_id: str, device_id: str) -> str:
    """Return the ID of the repair issue raised when a device goes silent."""
    return f"device_silent_{entry_id}_{device_id.upper()}"


def period_costs_removed_issue_id(entry_id: str) -> str:
    """Return the ID of the repair issue raised when cost sensors are removed."""
    return f"period_costs_removed_{entry_id}"


@dataclass(frozen=True, slots=True)
class GlowTopic:
    """The device and kind of message an MQTT topic is for."""

    device_id: str
    kind: TopicKind


def normalize_device_id(device_id: str | None) -> str:
    """Return a device ID in the form the IHD uses in its MQTT topics.

    The ID is the device's MAC address in upper case without separators,
    e.g. ``AABBCCDDEEFF``. A blank ID, like ``+``, matches every device.
    """
    normalized = (device_id or "").strip().upper().replace(":", "").replace(" ", "")
    return normalized or DEFAULT_DEVICE_ID


def normalize_topic_prefix(topic_prefix: str | None) -> str:
    """Return a topic prefix with wildcards, spaces and outer slashes removed."""
    normalized = (
        (topic_prefix or "").strip().replace("#", "").replace("+", "").replace(" ", "")
    )
    # Removing a wildcard level, e.g. "glow/+/home", leaves an empty level
    levels = [level for level in normalized.split("/") if level]
    return "/".join(levels) or DEFAULT_TOPIC_PREFIX


# A Glow device's ID is its MAC address, 12 hexadecimal digits
DEVICE_ID_PATTERN: Final = re.compile(r"[0-9A-Fa-f]{12}")


def is_valid_device_id(device_id: str) -> bool:
    """Return whether a normalised device ID is + or a Glow device's ID.

    Anything else, such as an MQTT wildcard or a slash, would make a topic
    filter that is invalid or never matches.
    """
    return device_id == DEFAULT_DEVICE_ID or bool(
        DEVICE_ID_PATTERN.fullmatch(device_id),
    )


def settings_overlap(
    topic_prefix: str,
    device_id: str,
    other_topic_prefix: str,
    other_device_id: str,
) -> bool:
    """Return whether two entries' settings would pick up the same device.

    The settings are expected to be normalised. Two entries for the same
    device would create sensors with the same unique IDs, and Home Assistant
    would refuse the second set. The sensors' unique IDs don't include the
    topic prefix, so the same device ID clashes under any prefix. Two entries
    that read every device only clash under the same prefix, as a device
    publishes under one prefix.
    """
    if topic_prefix == other_topic_prefix and DEFAULT_DEVICE_ID in (
        device_id,
        other_device_id,
    ):
        return True
    return device_id == other_device_id != DEFAULT_DEVICE_ID


def subscription_topic(topic_prefix: str, device_id: str) -> str:
    """Return the MQTT topic filter for one device's messages, or every device's."""
    return f"{topic_prefix}/{device_id}/#"


def parse_topic(
    topic_prefix: str,
    topic: str,
    *,
    require_mac: bool = True,
) -> GlowTopic | None:
    """Return the device and kind of message a topic is for.

    Returns None for a topic that isn't under the prefix, isn't one of the
    topics in ``TopicKind``, or whose device ID isn't a MAC address. Anyone
    who can publish under the prefix could otherwise add devices. With
    require_mac False, any device ID is accepted.
    """
    prefix = f"{topic_prefix}/"
    if not topic.startswith(prefix):
        return None
    device_id, _, rest = topic.removeprefix(prefix).partition("/")
    if not device_id or "+" in device_id or "#" in device_id:
        return None
    if require_mac and not DEVICE_ID_PATTERN.fullmatch(device_id):
        return None
    kind = _KIND_BY_TOPIC_END.get(rest)
    if kind is None:
        return None
    return GlowTopic(device_id=device_id, kind=kind)


# The part of each kind of topic after the device ID
_KIND_BY_TOPIC_END: Final = {
    TopicKind.STATE.value: TopicKind.STATE,
    f"SENSOR/{TopicKind.ELECTRICITY_METER}": TopicKind.ELECTRICITY_METER,
    f"SENSOR/{TopicKind.GAS_METER}": TopicKind.GAS_METER,
}


@dataclass(frozen=True, slots=True)
class GlowMessage:
    """A message from a Glow device, with its JSON payload decoded."""

    device_id: str
    kind: TopicKind
    payload: dict[str, Any]
    # When the IHD sent the message, or None if the payload has no timestamp
    timestamp: datetime | None


def payload_timestamp(payload: dict[str, Any]) -> datetime | None:
    """Return the timestamp of a payload, or None if it has no valid one.

    The IHD sends its timestamps in UTC, so one without a time zone is read
    as UTC.
    """
    timestamp = payload.get("timestamp")
    for meter in ("electricitymeter", "gasmeter"):
        if timestamp:
            break
        meter_data = payload.get(meter)
        if isinstance(meter_data, dict):
            timestamp = meter_data.get("timestamp")
    try:
        parsed = datetime.fromisoformat(timestamp)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def parse_message(
    topic_prefix: str,
    topic: str,
    payload: str | bytes | bytearray,
) -> GlowMessage | None:
    """Return a Glow message, or None if the topic or payload isn't one.

    Messages on other topics, and payloads that aren't a JSON object, are
    ignored rather than raising.
    """
    glow_topic = parse_topic(topic_prefix, topic)
    if glow_topic is None:
        return None
    try:
        data = json_loads_object(payload)
    except ValueError:
        return None
    return GlowMessage(
        device_id=glow_topic.device_id,
        kind=glow_topic.kind,
        payload=data,
        timestamp=payload_timestamp(data),
    )


def device_versions(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return the software and hardware versions from a STATE payload."""
    software = payload.get("software")
    hardware = payload.get("hardware")
    return (
        software if isinstance(software, str) else None,
        hardware if isinstance(hardware, str) else None,
    )


class InvalidValueError(ValueError):
    """A value from a payload can't be used as a sensor's state."""


def validate_state_value(value: Any, *, numeric: bool, timestamp: bool) -> Any:
    """Return a value from a payload if it can be a sensor's state.

    Home Assistant raises an error on every state write for a numeric sensor
    with a value that isn't a finite number, a timestamp sensor with a value
    that isn't a time zone aware datetime, or a state longer than 255
    characters. Raise InvalidValueError for those instead, so the sensor can
    report unknown and log it once. None, a missing value, is always valid.
    """
    if value is None:
        return None
    if timestamp:
        if isinstance(value, datetime) and value.tzinfo is not None:
            return value
        msg = f"{value!r} is not a time zone aware datetime"
        raise InvalidValueError(msg)
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        msg = f"{value!r} is not a number or text"
        raise InvalidValueError(msg)
    if numeric:
        try:
            number = float(value)
        except ValueError:
            msg = f"{value!r} is not a number"
            raise InvalidValueError(msg) from None
        if not isfinite(number):
            msg = f"{value!r} is not a finite number"
            raise InvalidValueError(msg)
        return number if isinstance(value, str) else value
    if len(str(value)) > MAX_LENGTH_STATE_STATE:
        msg = f"{value!r} is longer than {MAX_LENGTH_STATE_STATE} characters"
        raise InvalidValueError(msg)
    return value


def calculate_cost_today(meter_data: dict[str, Any]) -> float | None:
    """Return today's cost (standing charge + day kWh * unit rate)."""
    return calculate_period_cost(meter_data, "day", 1)


def calculate_period_cost(
    meter_data: dict[str, Any],
    field: str,
    days: int,
) -> float | None:
    """Return a period's cost from the IHD's kWh for it.

    The cost is the standing charge for each day of the period so far, plus
    the period's kWh at the current unit rate. The IHD only reports the
    current rates, so a period in which they changed is priced at the
    current ones.

    The IHD publishes ``null`` for the unit rate and/or standing charge when
    the supplier has not sent tariff data to the meter. Without the unit rate
    or the period's kWh the cost is unknown (None), rather than a figure that
    looks right but leaves out the usage. A missing standing charge counts as
    0, as some tariffs have none.
    """
    energy_import = meter_data["energy"]["import"]
    price = energy_import.get("price") or {}
    unit_rate = price.get("unitrate")
    kwh = energy_import.get(field)
    if unit_rate is None or kwh is None:
        return None
    cost: float = (price.get("standingcharge") or 0) * days + kwh * unit_rate
    return round(cost, 2)


def days_into_interval(
    message_time: datetime,
    meter_time_zone: tzinfo,
    meter_interval: MeterInterval,
) -> int:
    """Return which day of the meter's reset interval a message is from.

    The first day of the interval is 1, so this is the number of standing
    charges in the interval so far.
    """
    start = determine_last_reset(message_time, meter_time_zone, meter_interval)
    start_date = start.astimezone(meter_time_zone).date()
    return (message_time.astimezone(meter_time_zone).date() - start_date).days + 1


def gas_volume(payload: dict[str, Any], field: str, units_field: str) -> float | None:
    """Return a gas volume reading only if the IHD reports it in cubic metres.

    Some meters/IHDs populate the volume fields with the kWh figures and say
    so in the accompanying units field (e.g. "dayweekmonthvolunits": "kWh").
    Reporting those as m³ is wrong, and kWh can't be converted to m³ without
    the calorific value, so report the state as unknown instead.
    """
    energy_import = payload["gasmeter"]["energy"]["import"]
    units = energy_import.get(units_field)
    if units is not None and str(units).strip().lower() not in GAS_VOLUME_UNITS:
        return None
    value: float = energy_import[field]
    return value


def determine_last_reset(
    message_time: datetime,
    meter_time_zone: tzinfo,
    meter_interval: MeterInterval,
) -> datetime:
    """Return the start of the meter's current reset interval in UTC."""
    meter_datetime = message_time.astimezone(meter_time_zone)
    meter_midnight = datetime.combine(
        meter_datetime.date(),
        time.min,
        meter_datetime.tzinfo,
    )
    match meter_interval:
        case MeterInterval.DAY:
            last_reset = meter_midnight
        case MeterInterval.WEEK:
            last_reset = meter_midnight - timedelta(days=meter_midnight.weekday())
        case MeterInterval.MONTH:
            last_reset = meter_midnight.replace(day=1)
        case MeterInterval.YEAR:
            last_reset = meter_midnight.replace(day=1, month=1)
    return last_reset.astimezone(UTC)


# Gas meters report to 3 decimal places of a cubic metre
GAS_VOLUME_PRECISION = 3


@dataclass(slots=True)
class PeriodVolume:
    """Works out a period's gas volume from the lifetime volume reading.

    Some IHDs report the day, week and month volumes in kWh, which can't be
    turned into m³. The lifetime volume is still in m³, so a period's volume
    is the lifetime reading now less its reading when the period started.

    The reading at the start of a period is worked out from the last reading
    before it and the first one after it. A meter sends a reading every half
    hour or so, so they are close together, unless Home Assistant was off
    across the start. Then the gas used while it was off is shared between
    the two periods by time, as if it had been used at a steady rate.

    A period that started before the first reading is counted from that
    reading, so the first day, week and month after an install are short.
    """

    # When the current period started, in UTC
    period_start: datetime | None = None
    # The lifetime reading when the current period started
    start_volume: float | None = None
    # The latest lifetime reading and when it was taken
    last_volume: float | None = None
    last_time: datetime | None = None

    def update(
        self,
        reading_time: datetime,
        volume: float,
        period_start: datetime,
    ) -> float | None:
        """Add a lifetime reading and return the period's volume so far.

        Returns None for a reading older than the latest one.
        """
        last_time, last_volume = self.last_time, self.last_volume
        if last_time is not None and reading_time < last_time:
            return None
        if (
            self.period_start != period_start
            or self.start_volume is None
            or last_volume is None
        ):
            self.period_start = period_start
            self.start_volume = volume
            if (
                last_time is not None
                and last_volume is not None
                and last_time < period_start
                and last_volume <= volume
            ):
                # Share the gas used between the two readings by time
                share = (period_start - last_time) / (reading_time - last_time)
                self.start_volume = last_volume + (volume - last_volume) * share
        elif volume < last_volume:
            # The lifetime reading went backwards, e.g. a new meter. Keep the
            # period's volume so far and count on from the new reading.
            self.start_volume = volume - (last_volume - self.start_volume)
        self.last_time, self.last_volume = reading_time, volume
        return round(max(volume - self.start_volume, 0.0), GAS_VOLUME_PRECISION)

    def as_dict(self) -> dict[str, Any]:
        """Return the state to store across restarts."""
        return {
            "period_start": _isoformat(self.period_start),
            "start_volume": self.start_volume,
            "last_volume": self.last_volume,
            "last_time": _isoformat(self.last_time),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PeriodVolume:
        """Return the state stored before a restart, or a new one if invalid."""
        try:
            restored = cls(
                period_start=_parse_utc(data.get("period_start")),
                start_volume=_optional_float(data.get("start_volume")),
                last_volume=_optional_float(data.get("last_volume")),
                last_time=_parse_utc(data.get("last_time")),
            )
        except (TypeError, ValueError):
            return cls()
        if None in (restored.period_start, restored.start_volume) or None in (
            restored.last_time,
            restored.last_volume,
        ):
            return cls()
        return restored


def electricity_period_reading(
    payload: dict[str, Any],
    field: str,
) -> tuple[float, float | None, float | None]:
    """Return a period's import kWh, and the unit rate and standing charge.

    The field is the period's kWh field: day, week or month. Raises KeyError,
    TypeError or ValueError when the period's kWh is missing or any of them
    isn't a number. The rates are None when the IHD sends null.
    """
    energy_import = payload["electricitymeter"]["energy"]["import"]
    price = energy_import.get("price") or {}
    if not isinstance(price, dict):
        msg = f"{price!r} is not a price"
        raise TypeError(msg)
    kwh = _optional_float(energy_import.get(field))
    if kwh is None:
        msg = f"The {field}'s kWh is missing"
        raise ValueError(msg)
    return (
        kwh,
        _optional_float(price.get("unitrate")),
        _optional_float(price.get("standingcharge")),
    )


# The units a unit rate sensor can be in, and what to multiply its state by
# to get GBP/kWh
UNIT_RATE_UNITS: dict[str, float] = {
    "gbp/kwh": 1.0,
    "£/kwh": 1.0,
    "p/kwh": 0.01,
    "pence/kwh": 0.01,
}


def is_unit_rate_unit(unit: str | None) -> bool:
    """Return whether a sensor's unit is one a unit rate can be read in."""
    return (unit or "").replace(" ", "").lower() in UNIT_RATE_UNITS


def unit_rate_from_state(state: str, unit: str | None) -> float:
    """Return a unit rate sensor's state in GBP/kWh.

    Raises ValueError when the state isn't a number or its unit isn't one
    in UNIT_RATE_UNITS.
    """
    factor = UNIT_RATE_UNITS.get((unit or "").replace(" ", "").lower())
    if factor is None:
        msg = f"{unit!r} isn't a unit rate unit, such as GBP/kWh or p/kWh"
        raise ValueError(msg)
    rate = float(state)
    if not isfinite(rate):
        msg = f"{state!r} is not a finite number"
        raise ValueError(msg)
    return rate * factor


# How long either side of the start of a period the meter's running total
# can still be the previous period's
METER_RESET_GRACE = timedelta(minutes=30)


@dataclass(frozen=True, slots=True)
class PeriodReading:
    """Which of a meter's periods a reading of its running total is for."""

    # When the reading was taken, or the latest reading's time if the IHD's
    # clock was put back
    reading_time: datetime
    # The start of the period the reading is for, in UTC
    period_start: datetime
    # Whether the reading starts a new period
    new_period: bool


def resolve_period(  # noqa: PLR0913
    *,
    reading_time: datetime,
    period_start: datetime,
    kwh: float,
    last_reset: datetime | None,
    previous_kwh: float | None,
    last_time: datetime | None,
) -> PeriodReading | None:
    """Return which period a reading of a meter's running total is for.

    period_start is the start of the period the reading's time is in, the
    rest describe the latest reading used. Returns None for a reading that
    shouldn't be used:

    - One older than the latest reading whose total is lower, which arrived
      late. If its total isn't lower the IHD's clock was put back, and it is
      used as if taken at the latest reading's time.
    - A drop to 0 within a period, which is what the IHD sends when it can't
      read the meter.

    The meter resets its total a little after the period starts, so until
    the total goes down, readings up to half an hour after the start are for
    the period before. A total that goes down, other than to 0, within a
    period means the meter reset it at another time, e.g. midnight UTC for a
    meter set to another time zone. A new period starts at that reading.
    """
    if last_time is not None and reading_time < last_time:
        if previous_kwh is None or kwh < previous_kwh:
            return None
        reading_time = last_time
    if last_reset is None or previous_kwh is None or last_time is None:
        return PeriodReading(reading_time, period_start, new_period=True)
    if period_start < last_reset or (
        period_start > last_reset
        and kwh >= previous_kwh
        and last_time >= period_start - METER_RESET_GRACE
        and reading_time < period_start + METER_RESET_GRACE
    ):
        period_start = last_reset
    if period_start == last_reset and kwh < previous_kwh:
        if kwh == 0:
            return None
        period_start = reading_time
    return PeriodReading(
        reading_time,
        period_start,
        new_period=period_start != last_reset,
    )


@dataclass(slots=True)
class MeterPeriod:
    """Follows which period a meter's running total for a period is for.

    See resolve_period. Nothing is stored across restarts, the first reading
    after one is used as it is.
    """

    # When the current period started, in UTC
    last_reset: datetime | None = None
    # The latest reading's total and when it was taken
    previous_kwh: float | None = None
    last_time: datetime | None = None

    def update(
        self,
        reading_time: datetime,
        period_start: datetime,
        kwh: float,
    ) -> PeriodReading | None:
        """Add a reading and return which period it is for, None to skip it."""
        reading = resolve_period(
            reading_time=reading_time,
            period_start=period_start,
            kwh=kwh,
            last_reset=self.last_reset,
            previous_kwh=self.previous_kwh,
            last_time=self.last_time,
        )
        if reading is not None:
            self.last_reset = reading.period_start
            self.previous_kwh = kwh
            self.last_time = reading.reading_time
        return reading


def interval_end(
    period_start: datetime,
    meter_time_zone: tzinfo,
    meter_interval: MeterInterval,
) -> datetime:
    """Return the start of the interval after the one a time is in, in UTC."""
    meter_start = determine_last_reset(
        period_start,
        meter_time_zone,
        meter_interval,
    ).astimezone(meter_time_zone)
    match meter_interval:
        case MeterInterval.DAY:
            next_date = meter_start.date() + timedelta(days=1)
        case MeterInterval.WEEK:
            next_date = meter_start.date() + timedelta(days=7)
        case MeterInterval.MONTH:
            # Day 28 plus 4 days is always in the next month
            next_month = meter_start.date().replace(day=28) + timedelta(days=4)
            next_date = next_month.replace(day=1)
        case MeterInterval.YEAR:
            next_date = meter_start.date().replace(year=meter_start.year + 1)
    return datetime.combine(next_date, time.min, meter_time_zone).astimezone(UTC)


def period_reading_time(
    reading: PeriodReading,
    meter_time_zone: tzinfo,
    meter_interval: MeterInterval,
) -> datetime:
    """Return the time a reading counts as taken at in the period it is for.

    A reading just after the period ended that is still for it, as the
    meter hasn't reset yet, counts as taken at the period's end.
    """
    end = interval_end(reading.period_start, meter_time_zone, meter_interval)
    if reading.reading_time < end:
        return reading.reading_time
    return end - timedelta(microseconds=1)


@dataclass(slots=True)
class ZeroFilter:
    """Tells a real 0 from the 0 the IHD sends when it can't read the meter.

    A tariff's price can really be 0, so a 0 is used once a second reading
    in a row has it.
    """

    zero_seen: bool = False

    def accept(self, value: Any, *, trusted: bool = False) -> bool:
        """Return whether a value should be used.

        A trusted value, e.g. from a unit rate sensor, is used straight away.
        """
        if value != 0 or trusted:
            self.zero_seen = False
            return True
        if self.zero_seen:
            return True
        self.zero_seen = True
        return False


@dataclass(slots=True)
class VariablePeriodCost:
    """Works out a day's, week's or month's electricity cost as the rate changes.

    The IHD reports the period's kWh and the current unit rate. Each increase
    in the period's kWh is priced at the rate from the reading before it, as
    that rate applied while the energy was used. When the unit rate comes
    from a sensor, its changes between two readings are known, and the
    increase is shared between the rates by time, as if the energy was used
    at a steady rate. Each day of the period adds that day's standing charge.
    The cost so far and the latest reading are stored across restarts.

    Which period a reading is for is worked out by resolve_period. The kWh
    already used when a period is first seen, after setup or a restart
    across its start, is priced at the current rate, and the period's
    earlier days at the current standing charge.
    """

    # When the current period started, in UTC
    last_reset: datetime | None = None
    # The cost of the period's kWh so far, without the standing charges
    energy_cost: float = 0.0
    # The latest reading's period kWh and the unit rate it reported
    previous_kwh: float | None = None
    previous_rate: float | None = None
    # The latest standing charge reported, which is the current day's
    standing_charge: float | None = None
    # When the latest reading was taken
    last_message_time: datetime | None = None
    # Whether the latest reading's unit rate, or standing charge, was 0
    zero_rate_seen: bool = False
    zero_standing_charge_seen: bool = False
    # The standing charges of the period's days before the current one
    standing_charges: float = 0.0
    # The meter's date the current day's standing charge is for
    charge_day: date | None = None

    def has_price(self, unit_rate: float | None) -> bool:
        """Return whether a reading with this unit rate can be priced.

        A standing charge alone isn't enough, the cost would leave out the
        usage.
        """
        return unit_rate is not None or self.previous_rate is not None

    def _unit_rate(
        self,
        unit_rate: float | None,
        *,
        trust_zero_rate: bool,
    ) -> float | None:
        """Return a reading's unit rate, or None if it shouldn't be used."""
        zero_filter = ZeroFilter(self.zero_rate_seen)
        accepted = zero_filter.accept(unit_rate, trusted=trust_zero_rate)
        self.zero_rate_seen = zero_filter.zero_seen
        return unit_rate if accepted else None

    def _standing_charge(self, standing_charge: float | None) -> float | None:
        """Return a reading's standing charge, or None if it shouldn't be used."""
        zero_filter = ZeroFilter(self.zero_standing_charge_seen)
        accepted = zero_filter.accept(standing_charge)
        self.zero_standing_charge_seen = zero_filter.zero_seen
        return standing_charge if accepted else None

    def _increase_cost(
        self,
        kwh: float,
        end: datetime,
        rate_changes: Sequence[tuple[datetime, float]],
    ) -> float:
        """Return the cost of the kWh used since the latest reading.

        The kWh are shared by time between the rate from the latest reading
        and the rates it changed to before this one.
        """
        rate = self.previous_rate or 0.0
        start = self.last_message_time
        if start is None or end <= start:
            return kwh * rate
        changes = sorted(
            (change_time, change_rate)
            for change_time, change_rate in rate_changes
            if start < change_time < end
        )
        total = (end - start).total_seconds()
        cost = 0.0
        for change_time, change_rate in changes:
            cost += kwh * (change_time - start).total_seconds() / total * rate
            start, rate = change_time, change_rate
        return cost + kwh * (end - start).total_seconds() / total * rate

    def update(  # noqa: PLR0913
        self,
        reading_time: datetime,
        period_start: datetime,
        kwh: float,
        unit_rate: float | None,
        standing_charge: float | None,
        *,
        meter_time_zone: tzinfo,
        meter_interval: MeterInterval,
        trust_zero_rate: bool = False,
        rate_changes: Sequence[tuple[datetime, float]] = (),
    ) -> float | None:
        """Add a reading and return the period's cost so far.

        period_start is the start of the meter_interval the reading's time
        is in, in the meter's time zone. rate_changes are the unit rate
        sensor's changes since the latest reading. The period the cost is
        for is then last_reset. Returns None for a reading that is ignored.
        """
        reading = resolve_period(
            reading_time=reading_time,
            period_start=period_start,
            kwh=kwh,
            last_reset=self.last_reset,
            previous_kwh=self.previous_kwh,
            last_time=self.last_message_time,
        )
        if reading is None:
            return None
        counts_at = period_reading_time(reading, meter_time_zone, meter_interval)
        day = counts_at.astimezone(meter_time_zone).date()
        days = days_into_interval(counts_at, meter_time_zone, meter_interval)
        unit_rate = self._unit_rate(unit_rate, trust_zero_rate=trust_zero_rate)
        standing_charge = self._standing_charge(standing_charge)
        if reading.new_period or self.charge_day is None:
            charge = (
                standing_charge if standing_charge is not None else self.standing_charge
            )
            self.standing_charges = (charge or 0.0) * (days - 1)
        elif day > self.charge_day:
            # The days since the latest reading, at that day's standing charge
            self.standing_charges += (self.standing_charge or 0.0) * (
                day - self.charge_day
            ).days
        self.charge_day = day
        if standing_charge is not None:
            self.standing_charge = standing_charge
        if (
            reading.new_period
            or self.previous_kwh is None
            or self.previous_rate is None
        ):
            rate = unit_rate if unit_rate is not None else self.previous_rate
            self.energy_cost = kwh * (rate or 0.0)
            self.previous_rate = rate
        else:
            self.energy_cost += self._increase_cost(
                kwh - self.previous_kwh,
                reading.reading_time,
                rate_changes,
            )
            if unit_rate is not None:
                self.previous_rate = unit_rate
        # Until a rate is known the kWh can't be priced, so it is priced from
        # the first reading with one
        self.previous_kwh = kwh if self.previous_rate is not None else None
        self.last_reset = reading.period_start
        self.last_message_time = reading.reading_time
        return self._cost()

    def _cost(self) -> float:
        """Return the period's cost so far, with the standing charges."""
        return round(
            self.energy_cost + self.standing_charges + (self.standing_charge or 0.0),
            2,
        )

    def as_dict(self) -> dict[str, Any]:
        """Return the state to store across restarts."""
        return {
            "last_reset": _isoformat(self.last_reset),
            "energy_cost": self.energy_cost,
            "previous_kwh": self.previous_kwh,
            "previous_rate": self.previous_rate,
            "standing_charge": self.standing_charge,
            "last_message_time": _isoformat(self.last_message_time),
            "zero_rate_seen": self.zero_rate_seen,
            "zero_standing_charge_seen": self.zero_standing_charge_seen,
            "standing_charges": self.standing_charges,
            "charge_day": (
                self.charge_day.isoformat() if self.charge_day is not None else None
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VariablePeriodCost:
        """Return the state stored before a restart, or a new one if invalid.

        State stored by earlier versions, which only had the day's cost, has
        no standing_charges or charge_day.
        """
        try:
            energy_cost = _optional_float(data.get("energy_cost"))
            standing_charges = _optional_float(data.get("standing_charges"))
            charge_day = data.get("charge_day")
            return cls(
                last_reset=_parse_utc(data.get("last_reset")),
                energy_cost=energy_cost if energy_cost is not None else 0.0,
                previous_kwh=_optional_float(data.get("previous_kwh")),
                previous_rate=_optional_float(data.get("previous_rate")),
                standing_charge=_optional_float(data.get("standing_charge")),
                last_message_time=_parse_utc(data.get("last_message_time")),
                zero_rate_seen=data.get("zero_rate_seen") is True,
                zero_standing_charge_seen=(
                    data.get("zero_standing_charge_seen") is True
                ),
                standing_charges=(
                    standing_charges if standing_charges is not None else 0.0
                ),
                charge_day=(
                    date.fromisoformat(charge_day) if charge_day is not None else None
                ),
            )
        except (TypeError, ValueError):
            return cls()


def _isoformat(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        msg = f"{value!r} has no time zone"
        raise ValueError(msg)
    return parsed.astimezone(UTC)


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        msg = f"{value!r} is not a number"
        raise TypeError(msg)
    number = float(value)
    if not isfinite(number):
        msg = f"{value!r} is not a finite number"
        raise ValueError(msg)
    return number
