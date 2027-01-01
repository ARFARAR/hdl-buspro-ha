# HDL Buspro for Home Assistant

A Home Assistant integration for the HDL Buspro bus, over the IP gateway that is already on it. It finds the devices, shows their state as it changes on the bus and, once you allow it, controls them. Everything stays in your network: no cloud, no account.

It comes with [`tools/hdl_scan.py`](tools/hdl_scan.py), which finds and identifies devices without being able to switch anything, and with [`PROTOCOL.md`](PROTOCOL.md), a description of every telegram we know.

> [!WARNING]
> **Early version: some parts are not tested on real hardware.**
>
> - This release was rearranged for publication. It passes its automatic tests, but has not yet run on a live bus; the version before it did, on one installation.
> - `tools/hdl_scan.py` has been tried only against a simulated bus.
> - Moving curtain modules has never been tried, and contacts of dry-contact modules may never appear.
> - The installation steps follow the documentation of Home Assistant and have not been walked through from start to end.
>
> Keep control off until what you see matches your home, then try one device at a time. Details: [What works](#what-works). Reports of what works and what does not are [welcome](https://github.com/ARFARAR/hdl-buspro-ha/issues).

**Unofficial.** This project is not affiliated with, endorsed or supported by HDL. "HDL" and "Buspro" are names of their owners, used here only to say what the integration works with.

**New to HDL or to Home Assistant? Start with the [step-by-step guide](docs/getting-started.md).** It leads from an empty Home Assistant to the first automation, with what to do when something does not work. This page is the short reference.

## Before you start

- **Mains voltage.** The bus switches real loads. Wrong wiring or a wrong command can damage equipment or hurt people. Leave work on the electrical panel to an electrician.
- **Curtain relays come in pairs.** A room controller drives a curtain with two relays that must never be on together. List both under `protect` (see [the profile](#describe-your-installation)).
- **A relay may feed Home Assistant itself**, the router or the bus gateway. Find out what a channel does before you switch it.
- **The bus has no authentication.** Any host in the network can forge telegrams, and so switch your devices. Keep the gateway in a network you trust.

## What works

| Device | Type codes | In Home Assistant |
|---|---|---|
| Room controller (MHRCU-II.433) | `0x0E16` | switches, lights and states, only for the channels you describe |
| Dimmer (MDT04015.532) | `0x0290` | a light for each channel |
| Relay, two channels | `0x01EC`, `0x01FC` | a switch for each channel |
| Curtain module (MW02.431) | `0x02C9` | a cover for each of two curtains |
| AC controller (MAC01.431) | `0x0EE5` | climate: power, heat, cool, fan only, fan speed, setpoint |
| Wall panel | `0x08E9` | a temperature sensor; climate for the floor heatings you describe |
| Dry-contact module | `0x0173`, `0x018A` | a temperature sensor; contacts only as described below |

The integration was developed on one installation. There an earlier version read the devices as the table says, and its commands to channels, AC controllers and floor heatings worked.

Not verified, or missing:

- **Curtain modules**: the command to move a curtain comes from open-source projects and has never been tried. Open or closed is shown as unknown; the attribute `bus_state` holds the raw value.
- **Dry contacts**: a contact gets a binary sensor only once its state is heard on the bus, and on our bus no module sent it unasked. The integration does not ask, because one such request makes every relay module answer at once. Do not rely on these sensors.
- Curtains driven by relay pairs of a room controller cannot be moved.
- Presses of wall buttons are not passed to Home Assistant; the switches they cause are.
- Auto and dry modes of an AC are shown but not offered.
- Other regions and firmware revisions may differ. Names are read as cp1250 (Central European).

## Install

Needs Home Assistant 2026.12 or newer, in the same network as the gateway. In a container, Home Assistant needs the host's network to hear the gateway's broadcasts.

**Marketplace** (built into Home Assistant, the successor of HACS): *Settings > Marketplace > Add from link*, enter `https://github.com/ARFARAR/hdl-buspro-ha`, *Add*; open *HDL Buspro* in the list, *Install*; restart Home Assistant if it asks for it.

**By hand**: copy `custom_components/hdl_bus` into `config/custom_components`, restart Home Assistant.

Then:

1. Give the gateway a fixed IP address. The integration accepts telegrams from the confirmed address only, and a gateway that gets a new address restarts.
2. *Settings > Devices & services > Add integration > HDL Buspro.* It listens for up to ten seconds and shows the address it heard. Confirm it.
3. The devices appear within a minute, under the names stored in them.

Only one gateway may be active in the network: two of them repeat each other's telegrams.

### Safe by default

- **Control is off.** Until you tick *Allow control* in the options of the integration, every command is refused.
- **The channels of a room controller are hidden** until you describe them: the bus does not tell a lamp from a curtain motor or the water supply.
- A mistake the integration can see in the profile, such as an unknown key or a channel with two roles, is refused with its place. It cannot see a wrong number: check every channel before you allow control.

## Describe your installation

The options of the integration have a field for a profile in YAML. Every section is optional, and without a profile the other devices work as they are. **Write addresses in quotes**: YAML reads `3.10` as the number `3.1`, which is another device.

Every address and channel number on this page belongs to an invented house. On your bus any device may have any address, and any channel may do anything: nothing here tells what yours do.

```yaml
channels:
  "3.1":                      # address of a room controller
    switch: [30, 31]
    inverted_switch: [33]
    light: [44]
    show: [34]
    protect: [25, 26]
  "4.1":
    switch: [25]
floor_heating:
  range: [18, 32]
  floors:
    - {panel: "3.31", index: 0, probe: "3.41", relay: "3.1/37"}
    - {panel: "3.31", index: 1, probe: "3.42", relay: "3.1/38"}
ac:
  range: [17, 27]
  followers: ["3.22"]
heat_pump:
  relay: "3.1/36"
  entity: climate.heat_pump
  guard: ["3.23", "3.24"]
```

| Key | Meaning |
|---|---|
| `channels` | room controllers by address, each with lists of channel numbers. For other devices only `show` and `protect` have an effect: no commands to that channel |
| `switch` | relays shown as switches |
| `inverted_switch` | the same, but shown on while the relay is off: a valve that closes when powered, for one |
| `light` | dimmer channels shown as lights |
| `show` | shown as a binary sensor, never commanded |
| `protect` | not shown, never commanded. **Both relays of every curtain pair belong here** |
| `floor_heating.range` | lowest and highest setpoint offered, °C; `[20, 30]` if left out. Mind what the floor covering stands |
| `floors`: `panel`, `index` | the panel that is the thermostat, and the number of the floor in it, from 0 |
| `floors`: `probe` | the device whose temperature is the floor's |
| `floors`: `relay` | `"address/channel"` the panel switches for this floor; shown, never commanded, so do not list it elsewhere |
| `ac.range` | lowest and highest setpoint offered, °C; `[16, 30]` if left out. A controller refuses what is outside its own range |
| `ac.followers` | AC controllers that repeat another one: shown, not commanded |
| `heat_pump.relay` | the relay that changes a heat pump between heating (off) and cooling (on); shown as a choice of the two |
| `heat_pump.entity` | an entity whose state `heat` or `cool` is the pump's own word; it wins over the relay |
| `heat_pump.guard` | AC controllers that are put back into the pump's mode when someone chooses the opposite one at a wall panel |

A channel has one role; a channel listed twice is refused. With `heat_pump`, AC units accept only the modes that fit the pump, and only the fan while the pump's mode is unknown.

### Find out what a channel does

You need Python 3.12 or newer on any computer in the gateway's network; it may run next to Home Assistant.

```
python3 tools/hdl_scan.py               # find the devices: address, type code, kind, name
python3 tools/hdl_scan.py --read        # and read their state
python3 tools/hdl_scan.py --listen 60   # send nothing, print every telegram for a minute
```

Start `--listen`, press a wall button and look at what follows:

```
18:20:31     3.51  CHANNEL_CONTROL            -> 3.1      1e64000000  channel=30 level=100
18:20:31      3.1  CHANNEL_CONTROL_REPLY      -> 255.255  1ef86400000000000000  channel=30 success=True level=100
```

In this example the device `3.51` asked the device `3.1` to set channel 30 to 100 %, and `3.1` confirmed it: whatever just went on is wired to that channel. The tool can only search and read; it cannot switch anything.

We have no recording of a curtain on a room controller being moved, so do not rely on the listing to find its two relays: take them from the installer's papers. A channel you cannot explain does not belong under `switch`.

How to capture the traffic, read a telegram and work out what an unknown signal means: [the guide, step 11](docs/getting-started.md#11-capture-the-traffic-and-learn-from-it).

The levels of all channels and the unknown type codes are also in the diagnostics: *Settings > Devices & services > HDL Buspro*, three dots, *Download diagnostics*. The file holds the names of your devices, so look through it before you share it.

## Automations

The entity ids below are examples. An AC unit that goes off when a window stays open; the window sensor may come from any other integration:

```yaml
alias: AC off while the window is open
triggers:
  - trigger: state
    entity_id: binary_sensor.study_window
    to: "on"
    for: "00:02:00"
actions:
  - action: climate.turn_off
    target:
      entity_id: climate.study_ac_ac_1
```

A wall button that switches a relay can start anything else: a relay channel with no load on it is a free button.

```yaml
alias: Everything off with the button at the door
triggers:
  - trigger: state
    entity_id: switch.porch_relay_channel_2
    to: "on"
actions:
  - action: light.turn_off
    target:
      entity_id: all
  - action: climate.turn_off
    target:
      entity_id: climate.study_ac_ac_1
  - action: switch.turn_off
    target:
      entity_id: switch.porch_relay_channel_2
```

Night setpoint of a floor heating:

```yaml
alias: Floor heating at night
triggers:
  - trigger: time
    at: "23:00:00"
actions:
  - action: climate.set_temperature
    target:
      entity_id: climate.hall_panel_floor_heating_0
    data:
      temperature: 22
```

A command that the device does not confirm fails with an error, so an automation does not go on as if it had worked.

## Report an unknown device

Run `tools/hdl_scan.py`. A device it does not know is listed as `unknown`, and the output ends with a short text: paste it into [an issue](https://github.com/ARFARAR/hdl-buspro-ha/issues), with the model printed on the device and what it does. A few lines of `--listen` while you use the device help most.

Do not attach recordings made with `--save`: they hold the names of your rooms.

## How it is built

- `protocol`: the frame, the operations, the payloads. The only place that knows bytes.
- `bus`: the state of the bus. One pure function takes the state and an event and returns the new state and what to send. A device's values change only by its own telegrams.
- `catalog`: which entities the state stands for. `profile`: reads the profile.
- `link`: the socket and the clock around `bus`.
- The other files of `custom_components/hdl_bus` are the Home Assistant shell. It decides nothing.

The first four are pure: no network, no clock, no Home Assistant. `tests/bus_simulator.py` runs `bus` against fake devices, `tests/synthetic_house.py` is an invented house. The tests need only Python, and none of them touches port 6000:

```
python3 -m unittest
```

The tests of the shell, `python3 -m pytest tests/ha`, need `pytest-homeassistant-custom-component`; without Home Assistant they are skipped.

A new type code goes into `bus/kinds.py`, a new operation into `protocol` and `PROTOCOL.md`, with its mark: verified, open source or assumed.

## Acknowledgements

Facts about the protocol came from these projects, all under the MIT license: [eyesoft/home_assistant_buspro](https://github.com/eyesoft/home_assistant_buspro), [eyesoft/pybuspro](https://github.com/eyesoft/pybuspro) and [caligo-mentis/smart-bus](https://github.com/caligo-mentis/smart-bus).

## License

[MIT](LICENSE). No warranty of any kind: you use it at your own risk.
