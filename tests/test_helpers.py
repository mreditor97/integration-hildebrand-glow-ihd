"""Tests for the integration's helpers."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.hildebrand_glow_ihd.const import MeterInterval, TopicKind
from custom_components.hildebrand_glow_ihd.helpers import (
    GlowTopic,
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
    electricity_period_reading,
    entry_title,
    gas_volume,
    interval_end,
    is_unit_rate_unit,
    is_valid_device_id,
    normalize_device_id,
    normalize_topic_prefix,
    parse_message,
    parse_topic,
    payload_timestamp,
    period_reading_time,
    resolve_period,
    settings_overlap,
    subscription_topic,
    unit_rate_from_state,
    validate_state_value,
)
from tests.const import ELECTRICITY_PAYLOAD, GAS_PAYLOAD, STATE_PAYLOAD


@pytest.mark.parametrize(
    ("device_id", "expected"),
    [
        ("+", "Hildebrand Glow IHD"),
        ("", "Hildebrand Glow IHD"),
        (None, "Hildebrand Glow IHD"),
        (" AABBCCDDEEFF ", "Hildebrand Glow IHD (AABBCCDDEEFF)"),
    ],
)
def test_entry_title(device_id: str | None, expected: str) -> None:
    """The title names the device, unless every device is detected."""
    assert entry_title(device_id) == expected


@pytest.mark.parametrize(
    ("device_id", "expected"),
    [
        ("aa:bb:cc:dd:ee:ff", "AABBCCDDEEFF"),
        (" AABBCC DDEEFF ", "AABBCCDDEEFF"),
        ("+", "+"),
        ("", "+"),
        (None, "+"),
    ],
)
def test_normalize_device_id(device_id: str | None, expected: str) -> None:
    """Device IDs are upper case without separators, blank means every device."""
    assert normalize_device_id(device_id) == expected


@pytest.mark.parametrize(
    ("topic_prefix", "expected"),
    [
        ("glow", "glow"),
        (" glow/# ", "glow"),
        ("glow/+/home", "glow/home"),
        ("+", "glow"),
        ("glow/", "glow"),
        ("home/glow", "home/glow"),
        ("", "glow"),
        (None, "glow"),
    ],
)
def test_normalize_topic_prefix(topic_prefix: str | None, expected: str) -> None:
    """Prefixes lose wildcards, spaces and outer slashes, blank means glow."""
    assert normalize_topic_prefix(topic_prefix) == expected


def test_subscription_topic() -> None:
    """The subscription covers one device, or every device with +."""
    assert subscription_topic("glow", "+") == "glow/+/#"
    assert subscription_topic("glow", "AABBCCDDEEFF") == "glow/AABBCCDDEEFF/#"


@pytest.mark.parametrize(
    ("topic", "expected"),
    [
        ("glow/AABBCCDDEEFF/STATE", GlowTopic("AABBCCDDEEFF", TopicKind.STATE)),
        (
            "glow/AABBCCDDEEFF/SENSOR/electricitymeter",
            GlowTopic("AABBCCDDEEFF", TopicKind.ELECTRICITY_METER),
        ),
        (
            "glow/AABBCCDDEEFF/SENSOR/gasmeter",
            GlowTopic("AABBCCDDEEFF", TopicKind.GAS_METER),
        ),
        ("glow/AABBCCDDEEFF/SENSOR/other", None),
        ("glow/AABBCCDDEEFF", None),
        ("other/AABBCCDDEEFF/STATE", None),
        ("glowing/AABBCCDDEEFF/STATE", None),
        # Only the Glow topics, and device IDs that are MAC addresses
        ("glow/AABBCCDDEEFF/extra/STATE", None),
        ("glow/AABBCCDDEEFF/SENSOR/extra/gasmeter", None),
        ("glow/AABBCCDDEEFF/STATE/extra", None),
        ("glow/not-a-mac/STATE", None),
        ("glow/AABBCCDDEEF/STATE", None),
        ("glow//STATE", None),
    ],
)
def test_parse_topic(topic: str, expected: GlowTopic | None) -> None:
    """Only the three kinds of Glow topic under the prefix are recognised."""
    assert parse_topic("glow", topic) == expected


def test_parse_topic_with_nested_prefix() -> None:
    """A prefix with more than one level still finds the device ID."""
    assert parse_topic("home/glow", "home/glow/AABBCCDDEEFF/STATE") == GlowTopic(
        "AABBCCDDEEFF",
        TopicKind.STATE,
    )


def test_parse_state_message() -> None:
    """A STATE message is decoded with its own timestamp."""
    message = parse_message(
        "glow",
        "glow/AABBCCDDEEFF/STATE",
        json.dumps(STATE_PAYLOAD),
    )
    assert message is not None
    assert message.device_id == "AABBCCDDEEFF"
    assert message.kind is TopicKind.STATE
    assert message.payload == STATE_PAYLOAD
    assert message.timestamp == datetime(2022, 6, 11, 20, 54, 53, tzinfo=UTC)


@pytest.mark.parametrize(
    ("topic", "payload", "kind", "timestamp"),
    [
        (
            "glow/AABBCCDDEEFF/SENSOR/electricitymeter",
            ELECTRICITY_PAYLOAD,
            TopicKind.ELECTRICITY_METER,
            datetime(2022, 6, 11, 23, 38, tzinfo=UTC),
        ),
        (
            "glow/AABBCCDDEEFF/SENSOR/gasmeter",
            GAS_PAYLOAD,
            TopicKind.GAS_METER,
            datetime(2022, 6, 11, 20, 53, 52, tzinfo=UTC),
        ),
    ],
)
def test_parse_meter_message(
    topic: str,
    payload: dict[str, object],
    kind: TopicKind,
    timestamp: datetime,
) -> None:
    """A meter message takes its timestamp from the meter's data."""
    message = parse_message("glow", topic, json.dumps(payload).encode())
    assert message is not None
    assert message.kind is kind
    assert message.timestamp == timestamp


@pytest.mark.parametrize(
    ("topic", "payload"),
    [
        ("glow/AABBCCDDEEFF/STATE", "not json"),
        ("glow/AABBCCDDEEFF/STATE", "[1, 2]"),
        ("glow/AABBCCDDEEFF/OTHER", json.dumps(STATE_PAYLOAD)),
    ],
)
def test_parse_message_ignores_others(topic: str, payload: str) -> None:
    """Invalid JSON, non-object JSON and other topics aren't Glow messages."""
    assert parse_message("glow", topic, payload) is None


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"timestamp": "not a time"},
        {"timestamp": None},
        {"electricitymeter": "not an object"},
        {"gasmeter": {}},
    ],
)
def test_payload_without_timestamp(payload: dict[str, object]) -> None:
    """A missing or invalid timestamp is None rather than an error."""
    assert payload_timestamp(payload) is None


def _meter(day: float | None, price: dict[str, Any] | None) -> dict[str, Any]:
    """Return meter data with a day's usage and a price."""
    return {"energy": {"import": {"day": day, "price": price}}}


@pytest.mark.parametrize(
    ("meter_data", "expected"),
    [
        (ELECTRICITY_PAYLOAD["electricitymeter"], 0.9),
        (_meter(10, {"unitrate": 0.25, "standingcharge": None}), 2.5),
        # A standing charge alone would leave out the usage
        (_meter(10, {"unitrate": None, "standingcharge": 0.5}), None),
        (_meter(None, {"unitrate": 0.25, "standingcharge": 0.5}), None),
        (_meter(10, {"unitrate": None, "standingcharge": None}), None),
        (_meter(10, None), None),
    ],
)
def test_calculate_cost_today(
    meter_data: dict[str, Any],
    expected: float | None,
) -> None:
    """Cost is standing charge + usage * unit rate, unknown without either."""
    assert calculate_cost_today(meter_data) == expected


def test_gas_volume() -> None:
    """Volumes are only reported when the IHD says they're in cubic metres."""
    assert gas_volume(GAS_PAYLOAD, "cumulativevol", "cumulativevolunits") == 1500.2
    # The IHD reports the day/week/month volumes in kWh in this payload
    assert gas_volume(GAS_PAYLOAD, "dayvol", "dayweekmonthvolunits") is None


def test_gas_volume_without_units() -> None:
    """A volume without a units field is reported as it is."""
    payload = {"gasmeter": {"energy": {"import": {"dayvol": 1.5}}}}
    assert gas_volume(payload, "dayvol", "dayweekmonthvolunits") == 1.5


def test_gas_volume_missing_field() -> None:
    """A missing volume field raises KeyError, which the sensor handles."""
    with pytest.raises(KeyError):
        gas_volume({"gasmeter": {"energy": {"import": {}}}}, "dayvol", "units")


LONDON = ZoneInfo("Europe/London")


@pytest.mark.parametrize(
    ("message_time", "time_zone", "interval", "expected"),
    [
        # 00:38 BST on Sunday 12 June 2022
        (
            datetime(2022, 6, 11, 23, 38, tzinfo=UTC),
            LONDON,
            MeterInterval.DAY,
            datetime(2022, 6, 11, 23, 0, tzinfo=UTC),
        ),
        (
            datetime(2022, 6, 11, 23, 38, tzinfo=UTC),
            ZoneInfo("UTC"),
            MeterInterval.DAY,
            datetime(2022, 6, 11, 0, 0, tzinfo=UTC),
        ),
        # Weeks start on Monday 6 June
        (
            datetime(2022, 6, 11, 23, 38, tzinfo=UTC),
            LONDON,
            MeterInterval.WEEK,
            datetime(2022, 6, 5, 23, 0, tzinfo=UTC),
        ),
        (
            datetime(2022, 6, 11, 23, 38, tzinfo=UTC),
            LONDON,
            MeterInterval.MONTH,
            datetime(2022, 5, 31, 23, 0, tzinfo=UTC),
        ),
        # 1 January is in GMT, so midnight is 00:00 UTC
        (
            datetime(2022, 6, 11, 23, 38, tzinfo=UTC),
            LONDON,
            MeterInterval.YEAR,
            datetime(2022, 1, 1, 0, 0, tzinfo=UTC),
        ),
    ],
)
def test_determine_last_reset(
    message_time: datetime,
    time_zone: ZoneInfo,
    interval: MeterInterval,
    expected: datetime,
) -> None:
    """The last reset is the start of the interval in the meter's time zone."""
    assert determine_last_reset(message_time, time_zone, interval) == expected


def test_payload_timestamp_without_time_zone_is_utc() -> None:
    """The IHD's timestamps are in UTC, even without a time zone."""
    assert payload_timestamp({"timestamp": "2022-06-11T20:54:53"}) == datetime(
        2022,
        6,
        11,
        20,
        54,
        53,
        tzinfo=UTC,
    )


@pytest.mark.parametrize(
    ("value", "numeric", "timestamp", "expected"),
    [
        (None, True, False, None),
        (1, True, False, 1),
        (0.5, True, False, 0.5),
        ("1.5", True, False, 1.5),
        ("joined", False, False, "joined"),
        (100, False, False, 100),
        (
            datetime(2022, 6, 11, tzinfo=UTC),
            False,
            True,
            datetime(2022, 6, 11, tzinfo=UTC),
        ),
    ],
)
def test_validate_state_value(
    value: Any,
    numeric: bool,  # noqa: FBT001
    timestamp: bool,  # noqa: FBT001
    expected: Any,
) -> None:
    """Values that can be a sensor's state are returned."""
    assert validate_state_value(value, numeric=numeric, timestamp=timestamp) == (
        expected
    )


@pytest.mark.parametrize(
    ("value", "numeric", "timestamp"),
    [
        ("abc", True, False),
        ("inf", True, False),
        (float("nan"), True, False),
        (True, True, False),
        ([1], False, False),
        ({"a": 1}, False, False),
        ("x" * 256, False, False),
        (datetime(2022, 6, 11), False, True),  # noqa: DTZ001
        ("2022-06-11T00:00:00Z", False, True),
    ],
)
def test_validate_state_value_invalid(
    value: Any,
    numeric: bool,  # noqa: FBT001
    timestamp: bool,  # noqa: FBT001
) -> None:
    """Values that can't be a sensor's state raise InvalidValueError."""
    with pytest.raises(InvalidValueError):
        validate_state_value(value, numeric=numeric, timestamp=timestamp)


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


DAY_1 = _utc("2026-11-07T00:00:00")
DAY_2 = _utc("2026-11-08T00:00:00")


def _day(  # noqa: PLR0913, PLR0917
    cost: VariablePeriodCost,
    reading_time: datetime,
    period_start: datetime,
    kwh: float,
    unit_rate: float | None,
    standing_charge: float | None,
    **kwargs: Any,
) -> float | None:
    """Add a reading of the day's kWh, for a meter in UTC."""
    return cost.update(
        reading_time,
        period_start,
        kwh,
        unit_rate,
        standing_charge,
        meter_time_zone=UTC,
        meter_interval=MeterInterval.DAY,
        **kwargs,
    )


def test_period_volume_counts_from_first_reading() -> None:
    """A period that started before the first reading counts from it."""
    period = PeriodVolume()
    assert period.update(_utc("2026-11-07T12:00:00"), 3620.5, DAY_1) == 0.0
    assert period.update(_utc("2026-11-07T12:30:00"), 3621.0, DAY_1) == 0.5
    assert period.update(_utc("2026-11-07T23:30:00"), 3622.817, DAY_1) == 2.317


def test_period_volume_new_period() -> None:
    """A new period starts from the reading at its start."""
    period = PeriodVolume()
    period.update(_utc("2026-11-07T12:00:00"), 3620.0, DAY_1)
    period.update(_utc("2026-11-07T23:45:00"), 3621.0, DAY_1)
    # 15 minutes either side of midnight, half of the 0.2 m³ is today's
    assert period.update(_utc("2026-11-08T00:15:00"), 3621.2, DAY_2) == 0.1
    assert period.update(_utc("2026-11-08T01:00:00"), 3621.5, DAY_2) == 0.4


def test_period_volume_shares_gap_by_time() -> None:
    """Gas used while nothing was heard is shared between periods by time."""
    period = PeriodVolume()
    period.update(_utc("2026-11-07T18:00:00"), 3620.0, DAY_1)
    # Nothing heard for 12 hours, 6 of them today
    assert period.update(_utc("2026-11-08T06:00:00"), 3622.0, DAY_2) == 1.0


def test_period_volume_reading_goes_backwards() -> None:
    """A lifetime reading that goes backwards keeps the period's volume."""
    period = PeriodVolume()
    period.update(_utc("2026-11-08T01:00:00"), 3620.0, DAY_2)
    period.update(_utc("2026-11-08T02:00:00"), 3621.0, DAY_2)
    assert period.update(_utc("2026-11-08T03:00:00"), 5.0, DAY_2) == 1.0
    assert period.update(_utc("2026-11-08T04:00:00"), 5.5, DAY_2) == 1.5
    # A backwards reading across a reset starts the new period from it
    day_3 = DAY_2 + timedelta(days=1)
    assert period.update(_utc("2026-11-09T01:00:00"), 1.0, day_3) == 0.0


def test_period_volume_ignores_older_reading() -> None:
    """A reading older than the latest one is ignored."""
    period = PeriodVolume()
    period.update(_utc("2026-11-08T02:00:00"), 3621.0, DAY_2)
    assert period.update(_utc("2026-11-08T01:00:00"), 3620.0, DAY_2) is None
    assert period.update(_utc("2026-11-08T03:00:00"), 3621.5, DAY_2) == 0.5


def test_period_volume_round_trip() -> None:
    """The stored state is read back the same."""
    period = PeriodVolume()
    period.update(_utc("2026-11-08T01:00:00"), 3620.0, DAY_2)
    period.update(_utc("2026-11-08T02:00:00"), 3621.0, DAY_2)
    stored = json.loads(json.dumps(period.as_dict()))
    assert PeriodVolume.from_dict(stored) == period


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"period_start": "2026-11-08T00:00:00+00:00"},
        {
            "period_start": "not a time",
            "start_volume": 1,
            "last_volume": 1,
            "last_time": "2026-11-08T00:00:00+00:00",
        },
        {
            "period_start": "2026-11-08T00:00:00",
            "start_volume": 1,
            "last_volume": 1,
            "last_time": "2026-11-08T00:00:00+00:00",
        },
        {
            "period_start": "2026-11-08T00:00:00+00:00",
            "start_volume": "nan",
            "last_volume": 1,
            "last_time": "2026-11-08T00:00:00+00:00",
        },
        {
            "period_start": "2026-11-08T00:00:00+00:00",
            "start_volume": True,
            "last_volume": 1,
            "last_time": "2026-11-08T00:00:00+00:00",
        },
        {
            "period_start": 5,
            "start_volume": 1,
            "last_volume": 1,
            "last_time": "2026-11-08T00:00:00+00:00",
        },
    ],
)
def test_period_volume_invalid_stored_state(data: dict[str, Any]) -> None:
    """Unusable stored state starts afresh."""
    assert PeriodVolume.from_dict(data) == PeriodVolume()


def test_calculate_period_cost() -> None:
    """A period's cost has a standing charge for each day so far."""
    meter = {
        "energy": {
            "import": {
                "week": 4.761,
                "price": {"unitrate": 0.2061, "standingcharge": 0.4781},
            },
        },
    }
    # Monday, the first day of the week
    assert calculate_period_cost(meter, "week", 1) == 1.46
    assert calculate_period_cost(meter, "week", 3) == 2.42
    meter["energy"]["import"]["price"] = None
    assert calculate_period_cost(meter, "week", 3) is None


@pytest.mark.parametrize(
    ("message_time", "time_zone", "interval", "expected"),
    [
        # Monday 9 November 2026, the first day of the week
        (datetime(2026, 11, 9, 20, 32, tzinfo=UTC), UTC, MeterInterval.WEEK, 1),
        (datetime(2026, 11, 9, 20, 32, tzinfo=UTC), UTC, MeterInterval.MONTH, 9),
        (datetime(2026, 11, 8, 23, 59, tzinfo=UTC), UTC, MeterInterval.WEEK, 7),
        # 00:38 BST on Sunday 12 June 2022 is still Saturday in UTC
        (
            datetime(2022, 6, 11, 23, 38, tzinfo=UTC),
            ZoneInfo("Europe/London"),
            MeterInterval.WEEK,
            7,
        ),
        (datetime(2022, 6, 11, 23, 38, tzinfo=UTC), UTC, MeterInterval.WEEK, 6),
        (datetime(2022, 6, 11, 23, 38, tzinfo=UTC), UTC, MeterInterval.DAY, 1),
    ],
)
def test_days_into_interval(
    message_time: datetime,
    time_zone: ZoneInfo,
    interval: MeterInterval,
    expected: int,
) -> None:
    """The day of the interval counts from 1, in the meter's time zone."""
    assert days_into_interval(message_time, time_zone, interval) == expected


def test_variable_period_cost_prices_usage_at_previous_rate() -> None:
    """Each increase in kWh is priced at the rate from the reading before."""
    cost = VariablePeriodCost()
    # The kWh already used today is priced at the current rate
    assert _day(cost, _utc("2026-11-07T10:00:00"), DAY_1, 10.0, 0.1, 0.5) == 1.5
    # The rate changes to 0.3, the 2 kWh since were used at 0.1
    assert _day(cost, _utc("2026-11-07T11:00:00"), DAY_1, 12.0, 0.3, 0.5) == 1.7
    assert _day(cost, _utc("2026-11-07T12:00:00"), DAY_1, 13.5, 0.3, 0.5) == 2.15
    # A missing rate keeps the last one
    assert _day(cost, _utc("2026-11-07T13:00:00"), DAY_1, 14.5, None, None) == 2.45


def test_variable_period_cost_new_day() -> None:
    """A new day starts from the kWh reported at its first reading."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T23:00:00"), DAY_1, 10.0, 0.1, 0.5)
    assert _day(cost, _utc("2026-11-08T01:00:00"), DAY_2, 1.0, 0.4, 0.5) == 0.9
    assert cost.last_reset == DAY_2


def test_variable_period_cost_meter_resets_after_midnight() -> None:
    """A reading after midnight with yesterday's kWh doesn't stick."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T23:59:00"), DAY_1, 10.0, 0.1, 0.5)
    # The meter hasn't reset its day's kWh yet
    _day(cost, _utc("2026-11-08T00:00:10"), DAY_2, 10.0, 0.1, 0.5)
    # Now it has
    assert _day(cost, _utc("2026-11-08T00:01:10"), DAY_2, 0.05, 0.1, 0.5) == 0.51
    assert _day(cost, _utc("2026-11-08T06:00:00"), DAY_2, 2.0, 0.1, 0.5) == 0.7


def test_variable_period_cost_meter_resets_before_midnight() -> None:
    """The day's kWh going down starts a new day."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T22:00:00"), DAY_1, 10.0, 0.1, 0.5)
    assert _day(cost, _utc("2026-11-07T23:10:00"), DAY_1, 0.2, 0.1, 0.5) == 0.52
    assert _day(cost, _utc("2026-11-07T23:40:00"), DAY_1, 0.5, 0.1, 0.5) == 0.55


def test_variable_period_cost_no_rate_yet() -> None:
    """Without a unit rate, the kWh is priced from the first reading with one."""
    cost = VariablePeriodCost()
    assert not cost.has_price(None)
    assert cost.has_price(0.1)
    assert _day(cost, _utc("2026-11-07T10:00:00"), DAY_1, 10.0, None, 0.5) == 0.5
    assert cost.previous_kwh is None
    assert _day(cost, _utc("2026-11-07T11:00:00"), DAY_1, 12.0, 0.1, 0.5) == 1.7
    assert _day(cost, _utc("2026-11-07T12:00:00"), DAY_1, 13.0, 0.1, 0.5) == 1.8


def test_variable_period_cost_ignores_older_reading() -> None:
    """A reading older than the latest one is ignored."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T11:00:00"), DAY_1, 12.0, 0.1, 0.5)
    assert _day(cost, _utc("2026-11-07T10:00:00"), DAY_1, 10.0, 0.3, 0.5) is None
    assert _day(cost, _utc("2026-11-07T12:00:00"), DAY_1, 13.0, 0.1, 0.5) == 1.8


def test_variable_period_cost_ignores_zero_readings() -> None:
    """A 0 sent when the IHD can't read the meter doesn't lose the cost."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T10:00:00"), DAY_1, 10.0, 0.1, 0.5)
    assert _day(cost, _utc("2026-11-07T11:00:00"), DAY_1, 12.0, 0.3, 0.5) == 1.7
    # The day's kWh drops to 0
    assert _day(cost, _utc("2026-11-07T12:00:00"), DAY_1, 0.0, 0.3, 0.5) is None
    assert _day(cost, _utc("2026-11-07T13:00:00"), DAY_1, 13.0, 0.3, 0.5) == 2.0
    # The unit rate drops to 0
    assert _day(cost, _utc("2026-11-07T14:00:00"), DAY_1, 14.0, 0.0, 0.5) == 2.3
    assert _day(cost, _utc("2026-11-07T15:00:00"), DAY_1, 15.0, 0.3, 0.5) == 2.6


def test_variable_period_cost_zero_at_start_of_day() -> None:
    """A new day's first reading can be 0 kWh."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T23:30:00"), DAY_1, 10.0, 0.1, 0.5)
    assert _day(cost, _utc("2026-11-08T00:00:30"), DAY_2, 0.0, 0.1, 0.5) == 0.5
    assert _day(cost, _utc("2026-11-08T01:00:00"), DAY_2, 1.0, 0.1, 0.5) == 0.6


def test_variable_period_cost_holds_day_until_meter_resets() -> None:
    """Readings just after midnight with the day before's kWh stay in it."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T23:50:00"), DAY_1, 10.0, 0.1, 0.5)
    # Still the day before's kWh, and its cost
    assert _day(cost, _utc("2026-11-08T00:00:10"), DAY_2, 10.2, 0.1, 0.5) == 1.52
    assert cost.last_reset == DAY_1
    # The meter resets
    assert _day(cost, _utc("2026-11-08T00:02:00"), DAY_2, 0.01, 0.1, 0.5) == 0.5
    assert cost.last_reset == DAY_2


def test_variable_period_cost_new_day_without_reset() -> None:
    """Without a reset, the day starts half an hour after midnight."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T23:50:00"), DAY_1, 10.0, 0.1, 0.5)
    assert _day(cost, _utc("2026-11-08T00:40:00"), DAY_2, 10.5, 0.1, 0.5) == 1.55
    assert cost.last_reset == DAY_2


def test_variable_period_cost_off_across_midnight() -> None:
    """A first reading long after the last one starts the new day."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T20:00:00"), DAY_1, 10.0, 0.1, 0.5)
    assert _day(cost, _utc("2026-11-08T00:10:00"), DAY_2, 10.5, 0.1, 0.5) == 1.55
    assert cost.last_reset == DAY_2


def test_variable_period_cost_clock_put_back() -> None:
    """Readings are still used when the IHD's clock is put back."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-08T00:20:00"), DAY_2, 1.0, 0.1, 0.5)
    # The clock goes back an hour, into the day before
    assert _day(cost, _utc("2026-11-07T23:30:00"), DAY_1, 2.0, 0.1, 0.5) == 0.7
    assert cost.last_reset == DAY_2
    assert _day(cost, _utc("2026-11-07T23:40:00"), DAY_1, 3.0, 0.1, 0.5) == 0.8


def test_variable_period_cost_real_zero_rate() -> None:
    """A 0 unit rate is used once two readings in a row have it."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T10:00:00"), DAY_1, 10.0, 0.2, 0.5)
    # The first 0 could be a bad reading, so 0.2 is kept for now
    assert _day(cost, _utc("2026-11-07T10:01:00"), DAY_1, 10.0, 0.0, 0.5) == 2.5
    assert _day(cost, _utc("2026-11-07T10:02:00"), DAY_1, 10.1, 0.0, 0.5) == 2.52
    # Now the rate is 0
    assert _day(cost, _utc("2026-11-07T11:00:00"), DAY_1, 15.0, 0.2, 0.5) == 2.52
    assert _day(cost, _utc("2026-11-07T12:00:00"), DAY_1, 16.0, 0.2, 0.5) == 2.72


def test_variable_period_cost_round_trip() -> None:
    """The stored state is read back the same."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T11:00:00"), DAY_1, 12.0, 0.1, 0.5)
    stored = json.loads(json.dumps(cost.as_dict()))
    assert VariablePeriodCost.from_dict(stored) == cost


@pytest.mark.parametrize(
    "data",
    [
        {"energy_cost": "nan"},
        {"energy_cost": True},
        {"previous_kwh": "lots"},
        {"last_reset": "not a time"},
        {"last_reset": "2026-11-08T00:00:00"},
        {"last_message_time": 5},
    ],
)
def test_variable_period_cost_invalid_stored_state(data: dict[str, Any]) -> None:
    """Unusable stored state starts afresh."""
    assert VariablePeriodCost.from_dict(data) == VariablePeriodCost()


def test_electricity_period_reading() -> None:
    """A period's kWh and the prices are read from an electricity payload."""
    payload = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    energy_import = payload["electricitymeter"]["energy"]["import"]
    energy_import.update(
        {"day": 1.5, "price": {"unitrate": 0.2, "standingcharge": None}},
    )
    assert electricity_period_reading(payload, "day") == (1.5, 0.2, None)
    assert electricity_period_reading(payload, "week") == (141.71, 0.2, None)
    energy_import["price"] = None
    assert electricity_period_reading(payload, "day") == (1.5, None, None)


@pytest.mark.parametrize(
    ("day", "price", "error"),
    [
        (None, {}, ValueError),
        ("lots", {}, ValueError),
        (1.0, [0.2], TypeError),
        (1.0, {"unitrate": True}, TypeError),
    ],
)
def test_electricity_period_reading_invalid(
    day: Any,
    price: Any,
    error: type[Exception],
) -> None:
    """An unusable day's kWh or price raises."""
    payload = json.loads(json.dumps(ELECTRICITY_PAYLOAD))
    payload["electricitymeter"]["energy"]["import"].update({"day": day, "price": price})
    with pytest.raises(error):
        electricity_period_reading(payload, "day")


@pytest.mark.parametrize(
    ("state", "unit", "rate"),
    [
        ("0.25", "GBP/kWh", 0.25),
        ("0.25", "£/kWh", 0.25),
        ("25", "p/kWh", 0.25),
        ("-2.5", "p / kWh", -0.025),
    ],
)
def test_unit_rate_from_state(state: str, unit: str, rate: float) -> None:
    """A unit rate sensor's state is read in GBP/kWh."""
    assert unit_rate_from_state(state, unit) == pytest.approx(rate)


@pytest.mark.parametrize(
    ("state", "unit"),
    [
        ("0.25", None),
        ("0.25", "GBP"),
        ("unavailable", "GBP/kWh"),
        ("nan", "GBP/kWh"),
    ],
)
def test_unit_rate_from_state_invalid(state: str, unit: str | None) -> None:
    """An unusable unit rate sensor state raises."""
    with pytest.raises(ValueError, match=r"."):
        unit_rate_from_state(state, unit)


def test_variable_period_cost_trusted_zero_rate() -> None:
    """A trusted 0 unit rate is used straight away."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T10:00:00"), DAY_1, 10.0, 0.2, 0.5)
    _day(
        cost,
        _utc("2026-11-07T10:01:00"),
        DAY_1,
        10.0,
        0.0,
        0.5,
        trust_zero_rate=True,
    )
    assert _day(cost, _utc("2026-11-07T11:00:00"), DAY_1, 15.0, 0.2, 0.5) == 2.5


@pytest.mark.parametrize(
    ("device_id", "valid"),
    [
        ("+", True),
        ("AABBCCDDEEFF", True),
        ("aabbccddeeff", True),
        ("#", False),
        ("AABB/CCDDEEFF", False),
        ("AABBCCDDEEF+", False),
        ("AABBCCDDEE", False),
        ("GLOWGLOWGLOW", False),
    ],
)
def test_is_valid_device_id(device_id: str, valid: bool) -> None:  # noqa: FBT001
    """Only + or a MAC address makes a topic filter that works."""
    assert is_valid_device_id(device_id) is valid


@pytest.mark.parametrize(
    ("settings", "other", "overlap"),
    [
        (("glow", "+"), ("glow", "AABBCCDDEEFF"), True),
        (("glow", "+"), ("home", "AABBCCDDEEFF"), False),
        (("glow", "+"), ("glow", "+"), True),
        # A device publishes under one prefix only
        (("glow", "+"), ("home", "+"), False),
        (("glow", "AABBCCDDEEFF"), ("home", "AABBCCDDEEFF"), True),
        (("glow", "AABBCCDDEEFF"), ("glow", "112233445566"), False),
    ],
)
def test_settings_overlap(
    settings: tuple[str, str],
    other: tuple[str, str],
    overlap: bool,  # noqa: FBT001
) -> None:
    """Two entries overlap when they could read the same device."""
    assert settings_overlap(*settings, *other) is overlap
    assert settings_overlap(*other, *settings) is overlap


@pytest.mark.parametrize(
    ("unit", "valid"),
    [("GBP/kWh", True), ("p / kWh", True), ("W", False), (None, False)],
)
def test_is_unit_rate_unit(unit: str | None, valid: bool) -> None:  # noqa: FBT001
    """Unit rates can be read in pounds or pence per kWh."""
    assert is_unit_rate_unit(unit) is valid


def test_resolve_period_first_reading() -> None:
    """The first reading starts the period its time is in."""
    assert resolve_period(
        reading_time=_utc("2026-11-07T10:00:00"),
        period_start=DAY_1,
        kwh=5.0,
        last_reset=None,
        previous_kwh=None,
        last_time=None,
    ) == PeriodReading(_utc("2026-11-07T10:00:00"), DAY_1, new_period=True)


def test_meter_period_holds_period_until_meter_resets() -> None:
    """Readings just after a period starts with the old total stay in it."""
    period = MeterPeriod()
    period.update(_utc("2026-11-07T23:50:00"), DAY_1, 10.0)
    reading = period.update(_utc("2026-11-08T00:10:00"), DAY_2, 10.2)
    assert reading is not None
    assert reading.period_start == DAY_1
    assert not reading.new_period
    reading = period.update(_utc("2026-11-08T00:15:00"), DAY_2, 0.1)
    assert reading is not None
    assert reading.period_start == DAY_2
    assert reading.new_period


def test_meter_period_new_period_without_reset() -> None:
    """Without a reset, the period starts half an hour after it should."""
    period = MeterPeriod()
    period.update(_utc("2026-11-07T23:50:00"), DAY_1, 10.0)
    reading = period.update(_utc("2026-11-08T00:31:00"), DAY_2, 10.5)
    assert reading is not None
    assert reading.period_start == DAY_2


def test_meter_period_skips_zero_within_period() -> None:
    """A drop to 0 within a period is the IHD failing to read the meter."""
    period = MeterPeriod()
    period.update(_utc("2026-11-07T10:00:00"), DAY_1, 10.0)
    assert period.update(_utc("2026-11-07T11:00:00"), DAY_1, 0.0) is None
    # The 0 isn't kept, so the next reading carries on from 10
    reading = period.update(_utc("2026-11-07T12:00:00"), DAY_1, 11.0)
    assert reading is not None
    assert reading.period_start == DAY_1
    # A new period's first reading can be 0
    reading = period.update(_utc("2026-11-08T00:40:00"), DAY_2, 0.0)
    assert reading is not None
    assert reading.new_period


def test_meter_period_drop_starts_new_period() -> None:
    """A total that goes down within a period means the meter reset it."""
    period = MeterPeriod()
    period.update(_utc("2026-11-07T10:00:00"), DAY_1, 10.0)
    reading = period.update(_utc("2026-11-07T11:00:00"), DAY_1, 0.2)
    assert reading == PeriodReading(
        _utc("2026-11-07T11:00:00"),
        _utc("2026-11-07T11:00:00"),
        new_period=True,
    )
    # Later readings of the same day stay in that period
    reading = period.update(_utc("2026-11-07T12:00:00"), DAY_1, 0.5)
    assert reading is not None
    assert reading.period_start == _utc("2026-11-07T11:00:00")
    assert not reading.new_period


def test_meter_period_late_reading() -> None:
    """A late reading with a lower total is skipped."""
    period = MeterPeriod()
    period.update(_utc("2026-11-07T11:00:00"), DAY_1, 12.0)
    assert period.update(_utc("2026-11-07T10:00:00"), DAY_1, 10.0) is None
    # The clock was put back, the reading counts at the latest time
    reading = period.update(_utc("2026-11-07T10:30:00"), DAY_1, 12.5)
    assert reading == PeriodReading(
        _utc("2026-11-07T11:00:00"),
        DAY_1,
        new_period=False,
    )


@pytest.mark.parametrize(
    ("start", "interval", "expected"),
    [
        (DAY_1, MeterInterval.DAY, DAY_2),
        # Saturday 7 November 2026, the week ends on Sunday
        (DAY_1, MeterInterval.WEEK, _utc("2026-11-09T00:00:00")),
        (DAY_1, MeterInterval.MONTH, _utc("2026-12-01T00:00:00")),
        (_utc("2026-12-31T00:00:00"), MeterInterval.MONTH, _utc("2027-01-01T00:00:00")),
        (DAY_1, MeterInterval.YEAR, _utc("2027-01-01T00:00:00")),
        # Within a period, e.g. one started when the meter reset
        (_utc("2026-11-07T11:00:00"), MeterInterval.DAY, DAY_2),
    ],
)
def test_interval_end(
    start: datetime,
    interval: MeterInterval,
    expected: datetime,
) -> None:
    """The interval ends when the next one starts."""
    assert interval_end(start, UTC, interval) == expected


def test_interval_end_in_meter_time_zone() -> None:
    """The interval ends at midnight in the meter's time zone."""
    # 7 June 2022 started at 23:00 UTC on the 6th in the UK
    start = datetime(2022, 6, 6, 23, 0, tzinfo=UTC)
    assert interval_end(start, LONDON, MeterInterval.DAY) == datetime(
        2022,
        6,
        7,
        23,
        0,
        tzinfo=UTC,
    )


def test_period_reading_time() -> None:
    """A reading for the period before counts at the end of that period."""
    reading = PeriodReading(_utc("2026-11-08T00:10:00"), DAY_1, new_period=False)
    assert period_reading_time(reading, UTC, MeterInterval.DAY) == DAY_2 - timedelta(
        microseconds=1,
    )
    reading = PeriodReading(_utc("2026-11-07T10:00:00"), DAY_1, new_period=False)
    assert period_reading_time(reading, UTC, MeterInterval.DAY) == _utc(
        "2026-11-07T10:00:00",
    )


def test_zero_filter() -> None:
    """A 0 is used once a second reading in a row has it."""
    zero_filter = ZeroFilter()
    assert zero_filter.accept(0.2)
    assert not zero_filter.accept(0)
    assert zero_filter.accept(0)
    assert zero_filter.accept(0.2)
    assert not zero_filter.accept(0.0)
    assert zero_filter.accept(0.3)
    assert not zero_filter.accept(0)
    assert zero_filter.accept(0, trusted=True)
    assert zero_filter.accept(None)


WEEK_START = _utc("2026-11-09T00:00:00")


def _week(  # noqa: PLR0913
    cost: VariablePeriodCost,
    reading_time: datetime,
    kwh: float,
    unit_rate: float | None,
    standing_charge: float | None,
    **kwargs: Any,
) -> float | None:
    """Add a reading of the week's kWh, for a meter in UTC."""
    return cost.update(
        reading_time,
        determine_last_reset(reading_time, UTC, MeterInterval.WEEK),
        kwh,
        unit_rate,
        standing_charge,
        meter_time_zone=UTC,
        meter_interval=MeterInterval.WEEK,
        **kwargs,
    )


def test_variable_week_cost_standing_charges() -> None:
    """Each day of the week adds that day's standing charge."""
    cost = VariablePeriodCost()
    # Wednesday, the third day of the week. The first two days are charged
    # at the current standing charge.
    assert _week(cost, _utc("2026-11-11T10:00:00"), 10.0, 0.1, 0.5) == 2.5
    assert cost.last_reset == WEEK_START
    # Thursday, with a new standing charge. Wednesday's stays at 0.5.
    assert _week(cost, _utc("2026-11-12T10:00:00"), 12.0, 0.1, 0.6) == 3.3
    # Home Assistant is off for Friday, which is charged at Thursday's
    assert _week(cost, _utc("2026-11-14T10:00:00"), 13.0, 0.1, 0.6) == 4.6
    # The new week starts afresh
    assert _week(cost, _utc("2026-11-16T10:00:00"), 1.0, 0.2, 0.5) == 0.7
    assert cost.last_reset == _utc("2026-11-16T00:00:00")


def test_variable_week_cost_held_until_meter_resets() -> None:
    """Just after the week ends, its readings don't add the new day's charge."""
    cost = VariablePeriodCost()
    _week(cost, _utc("2026-11-15T23:50:00"), 100.0, 0.1, 0.5)
    # Sunday is the seventh day
    assert cost.standing_charges == 3.0
    # Monday 00:10, the meter's week hasn't reset yet
    assert _week(cost, _utc("2026-11-16T00:10:00"), 100.5, 0.1, 0.5) == 13.55
    assert cost.last_reset == WEEK_START
    assert cost.standing_charges == 3.0


def test_variable_cost_shares_usage_between_rate_changes() -> None:
    """The kWh between readings are shared by time between the rates."""
    cost = VariablePeriodCost()
    _day(cost, _utc("2026-11-07T10:00:00"), DAY_1, 10.0, 0.2, 0.0, trust_zero_rate=True)
    # The rate changes to 0.1 a quarter of the way through, and 0.4 halfway
    rate_changes = [
        (_utc("2026-11-07T10:30:00"), 0.4),
        (_utc("2026-11-07T10:15:00"), 0.1),
        # Outside the readings, so not used
        (_utc("2026-11-07T09:00:00"), 5.0),
    ]
    assert (
        _day(
            cost,
            _utc("2026-11-07T11:00:00"),
            DAY_1,
            14.0,
            0.4,
            0.0,
            trust_zero_rate=True,
            rate_changes=rate_changes,
        )
        # 2 + 1 kWh at 0.2 and 0.1, then 2 kWh at 0.4
        == 3.1
    )
    assert cost.previous_rate == 0.4


def test_variable_cost_zero_standing_charge() -> None:
    """A 0 standing charge is used once two readings in a row have it."""
    cost = VariablePeriodCost()
    assert _day(cost, _utc("2026-11-07T10:00:00"), DAY_1, 10.0, 0.1, 0.5) == 1.5
    assert _day(cost, _utc("2026-11-07T11:00:00"), DAY_1, 10.0, 0.1, 0.0) == 1.5
    assert _day(cost, _utc("2026-11-07T12:00:00"), DAY_1, 10.0, 0.1, 0.0) == 1.0


def test_variable_cost_reads_earlier_stored_state() -> None:
    """State stored by a version with only the day's cost is still read."""
    stored = {
        "last_reset": "2026-11-07T00:00:00+00:00",
        "energy_cost": 1.0,
        "previous_kwh": 10.0,
        "previous_rate": 0.1,
        "standing_charge": 0.5,
        "last_message_time": "2026-11-07T10:00:00+00:00",
        "zero_rate_seen": False,
    }
    cost = VariablePeriodCost.from_dict(stored)
    assert cost.charge_day is None
    assert cost.standing_charges == 0.0
    assert _day(cost, _utc("2026-11-07T11:00:00"), DAY_1, 12.0, 0.1, 0.5) == 1.7
