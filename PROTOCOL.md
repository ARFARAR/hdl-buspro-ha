# HDL Buspro over UDP

What this project knows about the telegrams of an HDL Buspro bus as its IP gateway repeats them on a local network. It is not an official description: it was put together from one live installation and from open-source projects.

Every fact carries one of three marks:

- **verified**: seen on a live bus;
- **open source**: taken from open-source projects (named in the [README](README.md#acknowledgements));
- **assumed**: a working interpretation, nothing proves it yet.

Where our sources disagree, the weaker mark is given. The mark of a command tells where its layout comes from: `0x0031`, `0x193A` and `0xE3D8` have been used with effect on one installation, `0xE3E0` has never been sent.

Numbers are hexadecimal where they start with `0x`; payload examples are hexadecimal without it.

## Transport

- UDP, port 6000 on both sides. **verified**
- The gateway broadcasts every telegram of the bus to the network. To send one, address it to the gateway. **verified**
- The gateway does not repeat what it received from the network: another program's requests are not heard, only the replies to them. **verified**
- There is no authentication and no encryption. Any host of the network can send a valid telegram. **verified**

One datagram is one telegram. Two-byte fields go high byte first. **verified** on more than 11,000 frames.

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | IPv4 address of the sender |
| 4 | 10 | `HDLMIRACLE` in ASCII |
| 14 | 2 | `AA AA`, start mark |
| 16 | 1 | length: counts itself, everything after it and the CRC, so 11 + the payload |
| 17 | 2 | source: subnet, device |
| 19 | 2 | type code of the source |
| 21 | 2 | operation code |
| 23 | 2 | target: subnet, device |
| 25 | n | payload |
| 25 + n | 2 | CRC |

The CRC is CRC-16/XMODEM (polynomial 0x1021, start value 0) over the bytes from the length to the end of the payload. The sender's IP address, the header and the start mark are not covered. **verified**

A search for devices, sent from 192.0.2.15 by the bus address 253.254:

```
c000020f 48444c4d495241434c45 aaaa 0b fdfe fffe 000e ffff a00d
IP       HDLMIRACLE           mark len src  type op   dst  CRC
```

## Addresses

- A device has a subnet and a device number, one byte each, written `3.10`. That is a text and not a decimal number: `3.10` and `3.1` are two devices. **verified**
- `255.255` as the target means everyone. **verified**
- `253.254` with the type code `0xFFFE` is what HDL's configuration tool uses by default, and what this integration sends from. Devices answer it. **verified**
- Channels, curtains, AC units and contact zones are numbered from 1. **verified**

## Operations

### Search and names

| Operation | Code | Payload | Mark |
|---|---|---|---|
| Search | `0x000E` | empty, to `255.255` | verified |
| Reply | `0x000F` | name of the device, 20 bytes | verified |
| Read a channel's name | `0xF00E` | channel | verified |
| Reply | `0xF00F` | channel, name of 20 bytes | verified |

The type code of a device is in the header of everything it sends.

Names fill a field of 20 bytes, padded with zeros and sometimes with spaces before them. The encoding is cp1250 (Windows-1250), not UTF-8. **verified** on one installation; other regions may use another code page, **assumed**. An unnamed channel answers with `/`. **verified** The room controller does not answer `0xF00E`. **verified**

### Channels: relays, dimmers, room controller

| Operation | Code | Payload | Mark |
|---|---|---|---|
| Read the levels | `0x0033` | empty | verified |
| Reply | `0x0034` | number of channels, then a level 0 to 100 for each | verified |
| Set a level | `0x0031` | channel, level, ramp time of two bytes | open source |
| Reply | `0x0032` | channel, flag, level | verified |

- The flag is `F8` for success. **verified** `F5` is a refusal. **open source**
- Real replies `0x0032` are ten bytes long; the meaning of the bytes after the level is unknown.
- Wall panels send `0x0031` with five payload bytes. **verified** Four are enough, and a ramp time of zero switches at once. **open source**
- The room controller reports 48 levels. **verified** Not all of them are outputs of its own. **assumed**

### Curtain modules

| Operation | Code | Payload | Mark |
|---|---|---|---|
| Read the state | `0xE3E2` | curtain | verified |
| Reply | `0xE3E3` | curtain, state, two bytes of unknown meaning | verified, the meaning of the state is not |
| Move | `0xE3E0` | curtain, action: 0 stop, 1 open, 2 close | open source, **never sent on our bus** |
| Reply | `0xE3E1` | curtain, state, as in `0xE3E3` | assumed |

### AC controllers

| Operation | Code | Payload | Mark |
|---|---|---|---|
| Read a unit | `0x1938` | number of the unit | verified |
| Reply | `0x1939` | block of 13 bytes | verified |
| Command | `0x193A` | block of 13 bytes | open source |
| Reply and broadcast | `0x193B` | block of 13 bytes | verified |

The block, on the example `01 00 17 14 18 19 19 13 01 01 00 18 00`:

| Byte | Example | Meaning | Mark |
|---|---|---|---|
| 0 | `01` | number of the unit in the controller | verified |
| 1 | `00` | unit of temperature: 0 °C, else °F | open source; only 0 was seen |
| 2 | `17` | room temperature, 23 | open source, agrees with the readings |
| 3 | `14` | setpoint of cooling, 20 | open source |
| 4 | `18` | setpoint of heating, 24 | open source |
| 5 | `19` | setpoint of auto, 25 | open source |
| 6 | `19` | setpoint of drying, 25 | open source |
| 7 | `13` | what the unit does now, see below | assumed |
| 8 | `01` | power: 0 off, 1 on | open source, agrees with the readings |
| 9 | `01` | mode: 0 cool, 1 heat, 2 fan, 3 auto, 4 dry | open source, agrees with the readings |
| 10 | `00` | fan: 0 auto, 1 high, 2 medium, 3 low | open source, agrees with the readings |
| 11 | `18` | setpoint in force, 24 | open source, agrees with the readings |
| 12 | `00` | sweep | open source; only 0 was seen |

Byte 7, as it matched what the units were seen to do: the high half is 0 cooling, 1 heating, 2 fan or idle at the setpoint, 3 off; the low half is the fan speed running now, 0 while the fan stands, else as in byte 10. The controller computes it; a command just carries the last one. **assumed**

To command a unit, send its last block with only the wanted bytes changed. A setpoint goes to byte 11 and to the setpoint of the mode (bytes 3 to 6). A change of the mode takes that mode's own setpoint into byte 11. The fan mode has no setpoint of its own. This is how wall panels do it. **verified**

Setpoints are whole degrees. A panel set to show half degrees may display a value the controller does not have. **verified**

### Temperature

| Operation | Code | Payload | Mark |
|---|---|---|---|
| Read a sensor | `0xE3E7` | sensor, 1 | verified |
| Reply | `0xE3E8` | sensor, whole degrees, then the degrees as a four-byte float, **low byte first** | verified |

Example: `01 17 d8a3b841` is 23.08 °C. A module without a probe answers 0.0. **verified**

### Dry contacts

| Operation | Code | Payload | Mark |
|---|---|---|---|
| Read a contact | `0x15CE` | `01`, zone | verified, **do not send it**, see [Surprises](#surprises) |
| Reply | `0x15CF` | `01`, zone, state 0 or 1 | verified; that 1 means closed is assumed |

Dry-contact modules and the relay type `0x01EC` answer. In all our recordings `0x15CF` came only as a reply to `0x15CE`, never unasked. **verified** A pressed button of a `0x01EC` module is told by `0xE3DB` instead, see [below](#heard-not-used-by-the-integration).

### Floor heating of a wall panel

The panel is the thermostat: it keeps the setpoint and switches the relay of the floor itself.

| Operation | Code | Payload | Mark |
|---|---|---|---|
| Read a floor | `0x1944` | index of the floor, from 0 | verified |
| Reply | `0x1945` | block of 12 bytes | verified |
| Report | `0x1947` | block of 12 bytes, broadcast on every change | verified |

| Byte of `0x1945` | Byte of `0x1947` | Meaning | Mark |
|---|---|---|---|
| | 0 | flag, `F8` success | verified |
| 0 | 1 | unit of temperature, 0 is °C | verified; only 0 was seen |
| 1 | | current temperature, whole degrees | open source |
| 2 | 2 | power: 0 off, 1 on | verified |
| 3 | 3 | mode; only 1 was seen | assumed |
| 4 | 4 | setpoint of the normal mode | verified |
| 5, 6, 7 | 5, 6, 7 | setpoints of day, night, away | open source |
| 8, 9, 10 | 8, 9, 10 | unknown | |
| 11 | 11 | index of the floor, from 0 | verified |

Examples: `00 1b 01 01 1a 19 19 19 00 00 01 00` is the reply of floor 0, on, 26 °C; `f8 00 00 01 19 19 19 19 00 00 01 01` reports floor 1 off, 25 °C. A panel also answers for a floor it does not have, with power off and byte 1 zero. **verified**

### Commands to a panel

| Operation | Code | Payload | Mark |
|---|---|---|---|
| Command | `0xE3D8` | kind, value, number, `00 04` | see the kinds |
| Reply and report | `0xE3D9` | kind, value, number | verified |

| Kind | Value | Number | Mark |
|---|---|---|---|
| `14` floor heating power | 0 off, 1 on | index of the floor + 1 | verified |
| `19` floor heating setpoint | whole degrees | index of the floor + 1 | reply verified; the request is assumed, built like the power command |

The command and its tail `00 04` were seen from relay modules `0x01EC` with a button on their input; the meaning of the tail is unknown. Panels report other kinds too, for their other pages; those are not decoded. The panel repeats the value it took: another value in the reply means that it refused ours.

### Heard, not used by the integration

| Code | Payload | Mark |
|---|---|---|
| `0xE3DB` | button report of the relay type `0x01EC`, broadcast: `11`, number of the button, state 0 or 1 | assumed: it matched the buttons as they were pressed |
| `0xDA44` | the room controller tells the time once a minute, usually twice in a row: year without the century, month, day, hour, minute, second, and a byte that was 0 on a Sunday, probably the day of the week | assumed: it matched the clock |

## A command, byte by byte

Channel 2 of the relay `1.50` to 100 %, at once, sent from 192.0.2.15 by the bus address 253.254 to UDP port 6000 of the gateway:

```
c000020f 48444c4d495241434c45 aaaa 0f fdfe fffe 0031 0132 02 64 0000 d7f0
IP       HDLMIRACLE           mark len src  type op   dst  ch lv time CRC
```

The relay answers everyone with `0x0032`: `02 f8 64` and bytes of unknown meaning. The same frame in Python, with the code of this project; it only prints the bytes:

```python
import tests  # run it in the root of the repository: this makes the pure packages importable
from hdl_bus.protocol import Opcode, Telegram, build_channel_control, encode

print(encode(Telegram(
    sender_ip=bytes([192, 0, 2, 15]), source=(253, 254), device_type=0xFFFE,
    opcode=Opcode.CHANNEL_CONTROL, target=(1, 50), payload=build_channel_control(2, 100))).hex())
```

A program of your own should wait for the reply, repeat once, keep 0.3 s between its telegrams, and never switch on both relays of a [curtain pair](#curtain-relays-of-a-room-controller).

## Type codes

All nine were seen on a live bus. A model is named only where it was read from the label of the device.

| Code | Device | Model |
|---|---|---|
| `0x0E16` | room controller: relays, dimmers, IP gateway | MHRCU-II.433 |
| `0x0290` | dimmer, four channels | MDT04015.532 |
| `0x02C9` | curtain module, two curtains | MW02.431 |
| `0x0EE5` | AC controller | MAC01.431 |
| `0x08E9` | wall panel with a temperature sensor; may be a floor thermostat | |
| `0x0173` | four dry contacts and a temperature sensor | |
| `0x018A` | the same, another type code | |
| `0x01EC` | relay, two channels, with button inputs | |
| `0x01FC` | relay, two channels | |

## Timing and losses

Measured on one bus that carries about five telegrams a second by itself. **verified**

- One search is not enough: from half of the devices to nearly all of them answered it. The replies collide. Search several times and join the results; replies keep coming for about four seconds.
- A reply takes 0.1 s in the middle case and up to 0.85 s.
- At 5 requests a second 55 of 62 were answered, at 20 a second 41 of 62. At one a second almost none is lost.
- Silence does not mean that a device is absent: ask again.

The integration therefore sends one request at a time, at least 0.3 s apart, waits 1.5 s for the reply and repeats once.

## Surprises

- **`0x15CE` starts a storm.** One request to one module is answered by that module and by every relay of the type `0x01EC` at once: 28 requests brought 163 replies. **verified** The integration never sends it and only takes a `0x15CF` that someone else asked for.
- **Two gateways make a loop.** With a second IP gateway switched on, on the same bus and in the same network, the first one carried 510 telegrams a minute instead of 320. **verified** Each seems to put on the bus what it hears from the other. **assumed** Run one gateway, and in a program accept telegrams from one address only.
- **A switch is announced to everyone.** A device broadcasts `0x0032` after any switch, also one made at a wall button. A reply carries no id of its request, so another person's switch of the same channel looks like a reply to yours. **verified**
- **An AC controller may echo a command it refuses.** It broadcasts the block it was sent and then its own unchanged block. A mode that is not enabled in its settings is refused without an error, and a setpoint outside its own range leaves the old one. Judge by the block that follows. **verified**
- **An AC controller may forward commands to another one.** A command to the second one is then undone by the first. **verified**
- **The gateway restarts when its network settings change**, also when DHCP gives it another address: about nine seconds of silence, and its relays drop for a moment. Give it a fixed address. **verified**
- **"Off" is the word of the controller**, not a measurement: what is wired to its outputs may still run. **verified**

## Curtain relays of a room controller

A room controller drives a curtain with a pair of ordinary relay channels: one opens, the other closes. **Both must never be on together: that can damage the motor.** On the bus they look like any other channel, nothing marks them as a pair, and a plain `0x0031` can switch both on. Whether the controller has an operation that moves such a curtain safely is not known.

The integration never sends a command to a channel listed under `protect`, and hides every channel of a room controller until it is described.
