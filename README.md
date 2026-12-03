# Home Assistant Hildebrand Glow IHD Integration

A Home Assistant custom integration for the **Hildebrand Glow IHD** (in-home display) and **Glow CAD**. It reads your smart meter data **locally over MQTT**: no cloud account or API polling is needed.

The device publishes the readings from your SMETS1/SMETS2 smart meter to your MQTT broker. This integration subscribes to those messages and creates Home Assistant sensors for electricity and gas usage, tariff prices, daily cost and device diagnostics, which you can use in the Energy dashboard.

![Glow device and sensors in Home Assistant](https://user-images.githubusercontent.com/1478003/173249987-4724af89-ceaa-4422-a426-4b8a2b16d98e.png)

## Contents

- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Sensors](#sensors)
- [Energy dashboard](#energy-dashboard)
- [Use cases](#use-cases)
- [Example automations](#example-automations)
- [How the data updates](#how-the-data-updates)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Deprecations](#deprecations)
- [Removing the integration](#removing-the-integration)
- [Development](#development)
- [Credits](#credits)

## Requirements

- A [Hildebrand Glow IHD or CAD](https://shop.glowmarkt.com/products/display-and-cad-combined-for-smart-meter-customers) paired with your smart meter.
- An MQTT broker, such as the Mosquitto broker add-on, and the [MQTT integration](https://www.home-assistant.io/integrations/mqtt/) set up in Home Assistant.
- Local MQTT turned on for your Glow device and pointed at your broker. This [guide by Joshua Cooper](https://medium.com/@joshua.cooper/glow-local-mqtt-f69b776b7af4) explains how.
- Home Assistant 2026.4 or newer. Installing from the Marketplace needs Home Assistant 2026.11 or newer, which includes it. On older versions, install manually.

The integration works with any device that publishes Glow's local MQTT messages: the Glow IHD and the Glow CAD, with SMETS1 or SMETS2 meters. It needs nothing from Hildebrand's cloud service.

## Installation

### Home Assistant Marketplace (recommended)

1. Open **Settings → Marketplace** and add this repository as a custom repository, with the type **Integration**:
   `https://github.com/mreditor97/integration-hildebrand-glow-ihd`
2. Search for **Hildebrand Glow IHD Integration** and install it.
3. Restart Home Assistant.

### Manual

1. Copy the `custom_components/hildebrand_glow_ihd` folder from this repository into your Home Assistant config folder's `custom_components` folder. The folder name must match the integration's domain, `hildebrand_glow_ihd`.
2. Restart Home Assistant.

## Configuration

Once your Glow device publishes to your broker, Home Assistant finds it and shows it under **Settings → Devices & services → Discovered**. Select **Add**, give it a name, choose the electricity tariff type and the meters' time zones, and submit. Each device found this way gets its own entry. Discovery only finds the default topic prefix, see [Known limitations](#known-limitations).

To add it yourself instead, go to **Settings → Devices & services → Add integration** and search for **Hildebrand Glow IHD Integration**.

| Option                       | Default           | Description                                                                                                                                                                                                                                            |
| ---------------------------- | ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Name                         | `Glow`            | The device's name, and the start of new entity IDs. For example, `Home` gives `sensor.home_electricity_import`.                                                                                                                                        |
| Device ID                    | `+`               | The device's ID: the part of its topics after the prefix, e.g. `glow/`**`AABBCCDDEEFF`**`/STATE`. One entry per device is best, and is what discovery gives. Leave it as `+`, or blank, to read every Glow device publishing under the prefix instead. |
| Topic prefix                 | `glow`            | The first part of the MQTT topic. Only change this if you changed it on the device.                                                                                                                                                                    |
| Electricity tariff type      | Fixed             | Choose **Variable** if the electricity unit rate changes during the day. The electricity cost sensors then add up each reading's usage at the rate at the time, see [Costs on a variable tariff](#costs-on-a-variable-tariff).                         |
| Electricity unit rate sensor | None              | Variable tariff only, set under **Configure**. A sensor with your current unit rate, see [Costs on a variable tariff](#costs-on-a-variable-tariff).                                                                                                    |
| Electricity meter time zone  | Your HA time zone | The time zone your electricity meter's daily total resets in.                                                                                                                                                                                          |
| Gas meter time zone          | Your HA time zone | The time zone your gas meter's daily total resets in. Some gas meters reset at midnight UTC (01:00 during British Summer Time). If yours does, choose `UTC`.                                                                                           |

Each Glow device appears as a device with the name you gave. Its electricity and gas sensors appear when the first message from each meter arrives, so a home without gas gets no gas sensors. If one entry with device ID `+` finds more than one device, they share the name and Home Assistant adds `_2` to the second device's entity IDs. To tell them apart, use one entry per device instead.

To change the electricity tariff type, the unit rate sensor or the time zones later, open the integration and select **Configure**. To change the name, device ID or topic prefix, open the entry's menu and select **Reconfigure**. When you change the device ID, the old device and its sensors are removed. The integration reloads to apply either.

Two entries can never read the same device:

- Each device ID can only be in one entry, whatever its topic prefix.
- Only one entry with device ID `+` can read each topic prefix.
- An entry with device ID `+` reads every device under its prefix, so it can't sit next to an entry for a single device with the same prefix. To change to one entry per device, delete the `+` entry or change it with **Reconfigure** first.

## Sensors

Home Assistant shows each sensor after its device's name, e.g. **Home Electricity: Import (Today)** for a device named `Home`, and new entity IDs start with the name, e.g. `sensor.home_electricity_import_today`. Entries added before setup asked for a name keep the device name **Glow &lt;device id&gt;**. Give them a name with **Reconfigure**.

### Electricity

| Sensor                                               | Unit    | Notes                                                                                                          |
| ---------------------------------------------------- | ------- | -------------------------------------------------------------------------------------------------------------- |
| Electricity: Import                                  | kWh     | Lifetime meter reading                                                                                         |
| Electricity: Import (Today / This week / This month) | kWh     | Reset by the meter                                                                                             |
| Electricity: Export                                  | kWh     | Lifetime export reading                                                                                        |
| Electricity: Power                                   | W       | Current demand                                                                                                 |
| Electricity: Import Unit Rate                        | GBP/kWh | Current unit rate, no long-term statistics                                                                     |
| Electricity: Unit Rate In Use                        | GBP/kWh | Variable tariff only: the rate the costs use, see [Costs on a variable tariff](#costs-on-a-variable-tariff)    |
| Electricity: Import Standing Charge                  | GBP     | Daily standing charge, no long-term stats                                                                      |
| Electricity: Cost (Today / This week / This month)   | GBP     | Fixed tariff: standing charges + usage × current rate. Variable tariff: usage is added up across rate changes. |

### Gas

| Sensor                                           | Unit    | Notes                                       |
| ------------------------------------------------ | ------- | ------------------------------------------- |
| Gas: Import                                      | kWh     | Lifetime meter reading                      |
| Gas: Import (Today / This week / This month)     | kWh     | Reset by the meter                          |
| Gas: Import Vol                                  | m³      | Lifetime volume reading                     |
| Gas: Import Vol (Today / This week / This month) | m³      | Reset by the meter, or worked out (below)   |
| Gas: Import Unit Rate                            | GBP/kWh | Current unit rate, no long-term statistics  |
| Gas: Import Standing Charge                      | GBP     | Daily standing charge, no long-term stats   |
| Gas: Cost (Today)                                | GBP     | Standing charge + today's usage × unit rate |
| Gas: Cost (This week / This month)               | GBP     | Standing charges + usage × current rate     |

There is no live gas power sensor: the IHD stopped publishing gas power in software update 1.8.13 (June 2022).

Some IHDs send the day, week and month gas volumes in kWh rather than m³, which can't be turned into m³ without the gas's calorific value. The integration then works them out from **Gas: Import Vol**: the lifetime reading now, less the reading when the period started in the gas meter's time zone. The first day, week and month after you add the integration count from its first gas reading, so they are short. When the IHD sends the volumes in m³, its own figures are used.

**Electricity: Power** is shown in W. A power sensor you already had in kW keeps that unit until you change it in the sensor's settings.

The cost sensors show unknown until the IHD reports a unit rate. A standing charge alone would leave out the usage.

The meter resets its day, week and month totals a little after each starts. Until it does, readings just after midnight still count for the day before, for up to half an hour. A reading of 0 in the middle of a period, which the IHD sends when it can't read the meter, is skipped. A price of 0 is shown once two readings in a row report it.

### Costs on a fixed tariff

The costs are worked out from the meter's kWh for the day, week or month: a standing charge for each day so far, plus the kWh at the current unit rate. Weeks start on Monday, like the meter's weekly totals. If the rate changed during the week or month, all of it is priced at the current rate, so choose **Variable** if your rate changes. The gas costs are always worked out this way.

Use the cost sensors instead of a Utility Meter helper on **Cost (Today)**: at midnight that cost falls to the day's standing charge rather than to 0, so a Utility Meter misses the standing charge every day.

### Costs on a variable tariff

In **Variable** tariff mode, the electricity cost sensors price each increase in the meter's kWh at the rate from the reading before it, as that rate applied while the energy was used. Each day adds that day's standing charge. The running costs are kept across Home Assistant restarts. When a day, week or month is first seen, after setup or a restart across its start, its usage so far is priced at the current rate, and its earlier days at the current standing charge.

The IHD may not report every change in the unit rate, for example on tariffs whose prices change every half hour. If you have a sensor with your current unit rate, such as one from your supplier's integration, select it as **Electricity unit rate sensor** under **Configure**. Its unit must be GBP/kWh, £/kWh, p/kWh or pence/kWh. The costs then use its rate, and fall back to the IHD's rate while it is unavailable. When its rate changes between two readings, the usage between them is shared between the rates by time, as if the energy was used steadily. A 0 from the sensor is used straight away.

**Electricity: Unit Rate In Use** shows the rate the costs are using: the unit rate sensor's when it can be read, and the IHD's otherwise. Its **Source** attribute is the unit rate sensor's entity ID, or `ihd`.

### Diagnostics

IHD software version, hardware, HAN (Zigbee) status, HAN RSSI and HAN LQI. The device page also shows the IHD's software and hardware versions.

The following diagnostic sensors are off by default. Turn them on from the device page if you want them:

- **IHD Zigbee Version** and **IHD SMETS Version**.
- **Electricity: Last Reading** and **Gas: Last Reading**: when each meter last sent a reading, useful to spot a gas meter that has stopped reporting. They change with every message, so they add to the recorder's database when turned on.

The unit rate and standing charge sensors are prices rather than running totals, so Home Assistant keeps their history but no long-term statistics.

## Energy dashboard

In **Settings → Dashboards → Energy**:

- **Electricity grid consumption:** `Electricity: Import`
- **Return to grid:** `Electricity: Export` (if you export)
- **Gas consumption:** `Gas: Import` (kWh) or `Gas: Import Vol` (m³)
- **Cost:** choose _Use an entity with current price_ and pick the matching **Import Unit Rate** sensor. On a variable electricity tariff, pick your supplier's rate sensor instead if you have one, as the IHD may not report every rate change. The gas unit rate is per kWh, so it only goes with `Gas: Import`. For `Gas: Import Vol`, use a price in GBP/m³ or leave cost tracking off.

The lifetime **Import** sensors give the most reliable statistics. The _Today_ sensors and _Cost (Today)_ reset every day, so a meter that resets at a time the integration doesn't expect, such as one with the wrong time zone set, can show up as a spike or a negative value.

## Use cases

- **Track your energy use and cost** in the Energy dashboard, with live electricity demand and the day's running cost.
- **Spot high usage as it happens**, for example an appliance left on, from the live **Electricity: Power** sensor.
- **Run things when power is cheap or demand is low**, using the unit rate and power sensors as conditions.
- **Keep an eye on the meters themselves**: the device goes unavailable if the IHD stops publishing, and **Gas: Last Reading** shows when the gas meter last reported.
- **Check your bill**: the unit rate and standing charge sensors show what your supplier has sent to the meter.

## Example automations

These use the entity IDs a new install named `Home` gets. Change them to match yours, which you can find on the device page. You can build the same automations in the automation editor.

Notify when the house draws more than 3 kW (3000 W) for 5 minutes:

```yaml
alias: High electricity demand
triggers:
  - trigger: numeric_state
    entity_id: sensor.home_electricity_power
    above: 3000
    for:
      minutes: 5
actions:
  - action: notify.notify
    data:
      message: >-
        Electricity demand has been over 3 kW for 5 minutes, it is now
        {{ states('sensor.home_electricity_power') }} W.
```

Notify when the gas meter hasn't reported for 2 hours. This needs **Gas: Last Reading**, which is off by default, so turn it on from the device page first. The 2 hours start again when Home Assistant restarts, and the sensor only exists once the gas meter has reported:

```yaml
alias: Gas meter stopped reporting
triggers:
  - trigger: state
    entity_id: sensor.home_gas_last_reading
    for:
      hours: 2
actions:
  - action: notify.notify
    data:
      message: The gas meter hasn't sent a reading for 2 hours.
```

Send the day's electricity cost every evening:

```yaml
alias: Daily electricity cost
triggers:
  - trigger: time
    at: "21:00:00"
actions:
  - action: notify.notify
    data:
      message: >-
        Electricity so far today: £{{ states('sensor.home_electricity_cost_today') }}.
```

## How the data updates

The Glow device pushes its readings to your MQTT broker, and the sensors update as each message arrives. Nothing is polled. How often readings arrive is up to the device and your meters: gas readings usually arrive much less often than electricity readings.

After a restart or reload, each sensor is unavailable until its first reading arrives, rather than unknown, so helpers such as Utility Meter don't log warnings while they wait. Gas sensors can take longest.

If a device publishes nothing at all for about 15 minutes, its sensors become unavailable until its next message, and a line is logged at info level each way. If it is still silent after 6 hours, a repair issue appears under **Settings → Repairs**. It goes away when the device publishes again, or when you delete the device. A device that went silent before a restart or reload isn't known until it publishes again, so it doesn't get the issue again. An entry for one device gets the 15 minute "no messages" issue instead.

Bad data is logged without filling the log. A message whose payload isn't JSON is logged once as a warning per topic, then at debug level until a readable message arrives on that topic. A sensor that receives a value it can't use, such as text where a number is expected, shows unknown, and the value is logged once as a warning, then at debug level until a usable value arrives. Missing fields, such as prices before your supplier sends them, are logged at debug level only.

## Troubleshooting

**No sensors appear.** If no message arrives in the 15 minutes after the integration is set up or reloaded, a repair issue appears under **Settings → Repairs**. Check that the device is publishing to your broker. Subscribe to `glow/#`, for example with MQTT Explorer or:

```sh
mosquitto_sub -h <broker> -u <user> -P <password> -t 'glow/#' -v
```

You should see `glow/<device id>/STATE`, `glow/<device id>/SENSOR/electricitymeter` and, if you have gas, `glow/<device id>/SENSOR/gasmeter`. If the topic prefix or device ID doesn't match your configuration, no sensors are created.

**Prices or cost show as unknown.** The device publishes `null` prices until your supplier sends tariff data to the meter. This depends on the supplier, not on this integration. The costs stay unknown until the unit rate is known.

**This week's import is the same as today's.** On a Monday it should be, as the meter's week starts on Monday.

**Daily values reset at 01:00 instead of midnight.** The meter resets its daily totals at midnight UTC, which is 01:00 during British Summer Time. The meter's own **Today** values keep resetting then. Open the integration, select **Configure** and set that meter's time zone to `UTC` (see [Configuration](#configuration)), so the integration's costs and statistics reset with the meter.

**Sensors are unavailable.** The device hasn't published for about 15 minutes. Check that it is powered, on your network and connected to the broker. After 6 hours a repair issue says so too.

**Reporting a problem.** Open the integration's menu and select **Download diagnostics**, then attach the file to an [issue](https://github.com/mreditor97/integration-hildebrand-glow-ihd/issues). It has the entry's settings and the latest message of each kind from each device, with device IDs, MAC addresses, the EUI and MPAN/MPRN numbers removed.

**Debug logging.** Open the integration and select **Enable debug logging**, reproduce the problem, then select **Disable debug logging** to download the log. Or add this to `configuration.yaml`, restart, and check the log:

```yaml
logger:
  logs:
    custom_components.hildebrand_glow_ihd: debug
```

## Known limitations

- Prices are always shown in GBP, the currency the device reports for UK meters.
- In **Variable** tariff mode without a unit rate sensor, a rate change is applied from the IHD's next reading. The usage before a cost was first seen, after setup or a restart across a day, week or month starting, is priced at the current rate.
- The gas costs for the week and month are priced at the current rate.
- When the device reports the day, week and month gas volumes in kWh, they are worked out from the lifetime volume, see [Gas](#gas). The first period after setup is short, and periods that started while Home Assistant was off are estimates.
- There is no gas power sensor, see [Gas](#gas).
- Discovery only finds devices using the default `glow` topic prefix. Add other prefixes by hand.
- A device's sensors appear only after its first message following a restart or reload.
- The integration trusts every message under the topic prefix, so anyone who can publish there can add devices or change readings. Only Glow topics with a 12 character device ID are read, but limit who can publish to `glow/#` with your broker's access control.

## Deprecations

- The `device_id` attribute on every sensor is deprecated and will be removed in a future major version. It holds the Glow device's MAC address, not the Home Assistant device ID that automations use as `device_id`. If a template reads it for the MAC address, read the device's connections instead, for example `device_attr(device_id('sensor.home_electricity_import'), 'connections')`.

## Removing the integration

1. Go to **Settings → Devices & services** and open **Hildebrand Glow IHD Integration**.
2. Open each entry's menu and select **Delete**.
3. If you installed it from the Marketplace, remove it there too, then restart Home Assistant. For a manual install, delete the `custom_components/hildebrand_glow_ihd` folder and restart.

Removing the integration doesn't change your Glow device or broker settings.

To remove one device that you have replaced, open its device page and select **Delete**. If it publishes again, it is added again with its next message.

See the [releases](https://github.com/mreditor97/integration-hildebrand-glow-ihd/releases) for what changed in each version.

## Development

The integration is in `custom_components/hildebrand_glow_ihd`. The files Home Assistant loads by name (`__init__.py`, `config_flow.py`, `sensor.py`, `diagnostics.py`, `repairs.py`, `manifest.json` and the translations) are at the top of that folder. `helpers.py` reads the topics and payloads the Glow device publishes and works out the costs and periods, `entity.py` has the base entity and `models.py` the runtime data.

The development tools need [uv](https://docs.astral.sh/uv/) and Python 3.14.2 or newer. Prettier, which `pre-commit` runs, also needs Node.js and `npm ci`. The tests run against the Home Assistant version that `pytest-homeassistant-custom-component` pins in `pyproject.toml`. CI also runs them against the oldest version supported.

```bash
uv sync
npm ci
uv run pytest
uv run mypy
uv run pre-commit run --all-files
```

A test fails if it leaves one of the integration's timers running after Home Assistant stops.

### Releasing

Release Drafter keeps a draft release up to date as pull requests are merged. Publishing it starts the Release workflow, which sets `version` in `manifest.json` to the release's tag, moves the tag to a commit with that version, and for a full release also commits the version to `master`. You don't need to change the version by hand. The workflow pushes with the repository's `GITHUB_TOKEN`, so branch protection or tag rules that block it would make it fail.

## Credits

- Originally created by [@megakid](https://github.com/megakid) as [ha_hildebrand_glow_ihd_mqtt](https://github.com/megakid/ha_hildebrand_glow_ihd_mqtt), and improved by its contributors.
- Inspired by and heavily based on [@robertalexa](https://github.com/robertalexa)'s [Home Assistant community thread](https://community.home-assistant.io/t/glow-hildebrand-display-local-mqtt-access-template-help/428638).
