# HDL Buspro in Home Assistant, step by step

This guide takes you from "there is an HDL panel on my wall" to lamps, blinds, air conditioning and floor heating in Home Assistant. You need no programming. Plan an evening: the installation takes minutes, finding out what each channel does takes the rest.

1. [How it fits together](#1-how-it-fits-together)
2. [What you need](#2-what-you-need)
3. [Look at the bus first](#3-look-at-the-bus-first)
4. [Give the gateway a fixed address](#4-give-the-gateway-a-fixed-address)
5. [Install the integration](#5-install-the-integration)
6. [Add it and look around](#6-add-it-and-look-around)
7. [Find out what the hidden channels do](#7-find-out-what-the-hidden-channels-do)
8. [Write the profile](#8-write-the-profile)
9. [Allow control, one lamp first](#9-allow-control-one-lamp-first)
10. [Rooms and automations](#10-rooms-and-automations)
11. [Capture the traffic and learn from it](#11-capture-the-traffic-and-learn-from-it)
12. [When something does not work](#12-when-something-does-not-work)
13. [Update, go back, remove](#13-update-go-back-remove)
14. [Words used here](#14-words-used-here)

**This is an early version, and some parts are not tested on real hardware**: see the [warning in the README](../README.md). If a step does not match what you see, please [tell us](https://github.com/ARFARAR/hdl-buspro-ha/issues).

Up to step 9 nothing in your home can be switched by mistake: the tool can only read, and the integration refuses every command until you allow it.

## 1. How it fits together

```
 wall panels, relays, dimmers,          IP gateway                 your home network
 AC controllers, sensors
        |                                   |                              |
        +------- Buspro bus (a cable) ------+------- network cable --------+---- Home Assistant
```

- All HDL devices hang on one cable, the **bus**, and talk to each other over it. A wall button does not switch a lamp itself: it sends a short message, a **telegram**, to the relay.
- An **IP gateway** repeats every telegram to your home network. It may be a small module of its own or part of another device, for example a room controller with a network socket.
- The integration listens to the gateway. It sees every button and every lamp at once, without asking. To switch something it sends the same kind of telegram a wall button would.

Your panels keep working exactly as before, also when Home Assistant is off.

## 2. What you need

- An HDL **Buspro** installation. HDL also makes KNX and wireless systems: those are not supported.
- An **IP gateway** on the bus, connected to your router. No free network socket on any HDL device means that you have none yet: ask your installer.
- **Home Assistant 2026.12 or newer**, in the same network as the gateway (not a guest network, not another VLAN). If you run it in a container, start the container with the host's network (`network_mode: host`), or it will not hear the gateway.
- A computer in the same network with **Python 3.12 or newer** for step 3. Get it from [python.org](https://www.python.org/downloads/).
- Useful: the papers your installer left, above all the list of channels of the room controller.

## 3. Look at the bus first

This step proves that the gateway talks to your network, before you install anything.

1. On the page of this project on GitHub, choose *Code*, then *Download ZIP*, and unpack it.
2. Open a terminal in the unpacked folder. On Windows: open the folder, right-click an empty place, *Open in Terminal*. On a Mac: type `cd ` with a space in Terminal, drag the folder into the window, press Enter.
3. Run:

   ```
   python3 tools/hdl_scan.py
   ```

   On Windows write `py` instead of `python3`, here and below. If the system asks whether Python may use the network, allow it.

After about a quarter of a minute you see your devices. This guide shows an invented house: **the addresses, the channel numbers and what they do will be others in yours**, since an installer is free to choose them.

```
address  type    kind         name
3.1      0x0E16  RCU          Room controller
3.10     0x0290  DIMMER       Hall dimmer
3.12     0x02C9  CURTAIN      Curtains
3.21     0x0EE5  AC           Study AC
3.31     0x08E9  PANEL        Hall panel
3.41     0x0173  DRY_CONTACT  Floor probe
3.51     0x01EC  RELAY        Küche
3.52     0x01FC  RELAY        Porch relay
7.5      0x7A01  unknown      Stranger
```

| Column | What it tells |
|---|---|
| address | the device's place on the bus. It is a text: `3.1` and `3.10` are two devices |
| type | what the device is, as a code |
| kind | what we know the code to be. `RCU` is a room controller: many relays and dimmers in one box |
| name | what your installer called it |

**Save this list.** You will need the addresses in step 8.

- The first line of the output, `gateway …`, shows the gateway's address in your network. Write it down.
- A device is missing? Run the tool again: answers get lost on a busy bus, and one run may miss a few.
- `unknown`? The integration will not show that device yet. The output ends with a short text for [a report](https://github.com/ARFARAR/hdl-buspro-ha/issues): that is how support for it gets added.
- `No Buspro gateway was heard`? See [step 12](#12-when-something-does-not-work).

## 4. Give the gateway a fixed address

The integration accepts telegrams from one address only, the one you confirm. If your router gives the gateway another address one day, the integration goes silent.

In the settings of your router find the list of connected devices, the one with the address from step 3, and reserve that address for it. Routers call this *DHCP reservation*, *static lease* or *fixed IP*.

Reserve the address it has now. A gateway that gets a new address restarts: the bus was seen to go silent for some nine seconds, and the relays of that device to drop for a moment.

## 5. Install the integration

**From the Marketplace** (it is part of Home Assistant; before 2026.11 it was the add-on known as HACS). You need to be an administrator and to have a free GitHub account.

1. *Settings > Marketplace*. The first time, read the warning and accept it.
2. *Add from link*, in the upper right corner.
3. Paste `https://github.com/ARFARAR/hdl-buspro-ha` and choose *Add*. If Home Assistant asks you to connect GitHub, follow the steps it shows. If it asks for the type, choose the integration.
4. Open *HDL Buspro* in the list and choose *Install*, then *Install* again.
5. Restart Home Assistant if it asks for it.

**By hand**, if you prefer: copy the folder `custom_components/hdl_bus` from the ZIP of step 3 into the folder `custom_components` next to your `configuration.yaml` (create it if it is not there). The result must be `custom_components/hdl_bus/manifest.json`. Then restart Home Assistant.

## 6. Add it and look around

1. *Settings > Devices & services > Add integration*, search for *HDL Buspro*.
2. It listens for up to ten seconds and shows an address. **Compare it with the one from step 3**, then confirm.
3. Wait a minute. The devices appear under the names from your list.

Now walk through your home and compare:

- Press a wall button of a lamp on a relay or a dimmer: its entity changes within a second.
- Compare the temperature of a panel with the one in Home Assistant.
- Try to switch something in Home Assistant: you get an error. That is right, control is still off.

What you do not see yet: the channels of a **room controller** and **floor heatings**. The bus tells that channel 30 exists, but not whether it is a lamp, a blind motor or the water supply. You will tell the integration in the next two steps. No room controller and no floor heating in your list? Go on to [step 9](#9-allow-control-one-lamp-first).

## 7. Find out what the hidden channels do

Make a table on paper: channel, what it does, how you know. Fill it from three sources.

**The installer's papers**, or the installer. The best source, and for blind motors the only safe one.

**Listening.** Start this, then press one wall button at a time and note the time:

```
python3 tools/hdl_scan.py --listen 60
```

```
08:26:40     3.51  BUTTON_REPORT              -> 255.255  110201  button=2 state=1 (assumed)
08:26:40     3.51  CHANNEL_CONTROL            -> 3.1      1e64000000  channel=30 level=100
08:26:40      3.1  CHANNEL_CONTROL_REPLY      -> 255.255  1ef86400000000000000  channel=30 success=True level=100
```

Read it from left to right: time, who sent it, what it is, to whom, the raw data, what it means. Here somebody pressed button 2 of the device `3.51`; it asked the device `3.1` to set channel 30 to 100 %, and `3.1` said that it did. A light went on? Then channel 30 of `3.1` is that light. Other lines in between are the normal talk of the bus: temperatures, air conditioning, the clock.

**Comparing.** `python3 tools/hdl_scan.py --read` prints which channels are on. Run it, switch one thing at the wall, run it again: the channel that changed is the one.

### Curtains and blinds on a room controller

Read this even if you skip the rest. Such a motor hangs on **two** relays, one for each direction. **If both are ever on together, the motor can be damaged.** Nothing on the bus marks them as a pair, and we have no recording of such a blind being moved, so we cannot tell you what to look for in the listing. Therefore:

- take the numbers of the pairs from the installer's papers;
- put both channels of every pair under `protect` in the profile;
- **a channel you cannot explain with certainty never goes under `switch`.** Leave it out: it stays hidden and nothing commands it.

Curtains on their own curtain module (kind `CURTAIN`) are different: the module takes care of the directions.

### Channels that need thought

Look for these before you make anything a switch: a channel that feeds something you cannot do without, such as heating, water, a freezer, your router or Home Assistant itself. Use `show` for them: you see the state, and nobody can switch them by mistake.

## 8. Write the profile

The profile is a short text that tells the integration what you found. Start small, with the lamps you are sure of:

```yaml
channels:
  "3.1":
    switch: [30]
    light: [44]
    protect: [25, 26]
```

It says: in the room controller `3.1`, channel 30 is a switch, channel 44 is a dimmed light, 25 and 26 are the two relays of a blind. Put the numbers you found in their place.

1. *Settings > Devices & services > HDL Buspro*, and open the options of the entry (the gear icon or *Configure*).
2. Paste the text into *Profile of the house*. Leave *Allow control* off for now.
3. Submit. The integration reloads, and the new entities appear.

Three rules for the text:

- **Addresses always in quotes**, `"3.10"`. Without quotes it is the number 3.1, and that is another device.
- The spaces at the start of the lines matter. Copy the example and change the numbers.
- One channel, one role. If you make a mistake that can be recognized, the form says where it is and keeps your text.

A wrong *number* cannot be recognized: if you write 31 for 30, you get a switch for the wrong thing. So check every new entity: use the wall button and see whether the right one changes.

### Floor heating

The wall panel is the thermostat; you need four things for each floor:

```yaml
floor_heating:
  range: [20, 28]
  floors:
    - {panel: "3.31", index: 0, probe: "3.41", relay: "3.1/37"}
```

| Key | Where to find it |
|---|---|
| `panel` | the address of the panel on which you set this floor |
| `index` | the number of the floor in that panel, counted from 0. With one floor it is 0 |
| `probe` | the device with the sensor in the floor: look for the one whose temperature follows the floor |
| `relay` | controller and channel the panel switches. Change the setpoint at the panel by a few degrees up and watch `--listen`: `CHANNEL_CONTROL` from the panel shows the channel. It may take some minutes |

Set `range` to what your floor covering stands. Wood often stands less than tiles: ask whoever laid it.

### Air conditioning and heat pumps

AC controllers work without a profile. Two cases need one:

- A unit goes back to its old state a moment after you change it: another controller commands it. List it under `followers`.
- Heating and cooling come from one heat pump, and a relay of the room controller changes it over: see `heat_pump` in the [README](../README.md#describe-your-installation), where every key is explained.

## 9. Allow control, one lamp first

1. Pick a lamp you can see.
2. In the options of the integration tick *Allow control* and submit.
3. Switch that lamp from Home Assistant. It must go on, and the entity must show it.
4. Go on one by one: every switch, every light, every AC unit. Stay in the room when you try something for the first time.
5. Curtain modules last, with your eyes on the curtain and a hand near the wall button. We have never tried this command on real hardware: please [tell us](https://github.com/ARFARAR/hdl-buspro-ha/issues) how it went.

Something unexpected happened? Switch it back at the wall, untick *Allow control*, and look for the number in the profile.

## 10. Rooms and automations

- Open each device under *Devices & services > HDL Buspro* and give it an area. Names can be changed there too; your panels keep theirs.
- Now everything Home Assistant can do works with HDL: dashboards, voice assistants, schedules, scenes. A first automation without any code: *Settings > Automations & scenes > Create automation*, *When*: the sun sets, *Then do*: turn on a light, pick an HDL light.
- Ready examples, also for using a wall button for something else than a lamp: [README](../README.md#automations).
- To see what your devices say to each other, and to find signals nobody has described yet, go on to step 11. Every telegram we know is in [PROTOCOL.md](../PROTOCOL.md), byte by byte.

## 11. Capture the traffic and learn from it

Everything your HDL devices say passes the gateway in the open. Watching it is the best way to understand your installation, and it is how the tables in [PROTOCOL.md](../PROTOCOL.md) were made. Listening cannot switch anything. Do it only in your own home, or where the people who live there agreed.

### Capture

**With the tool of this project.** It shows every telegram already decoded:

```
python3 tools/hdl_scan.py --listen 600                         # watch for ten minutes
python3 tools/hdl_scan.py --listen 600 --save evening.capture  # and keep the raw bytes
```

`--save` needs a new file name each time. A line of the file is the time, the IP address of the sender and the bytes of the telegram. To see only one device, filter by its address: add `| grep " 3.51 "` on a Mac or Linux, `| findstr /C:" 3.51 "` on Windows.

**With Wireshark**, if you know it or want to see the bare packets: start a capture on your network interface and type `udp.port == 6000` as the display filter. The word `HDLMIRACLE` in the bytes shows that you found the bus. On a system without a screen `tcpdump` does the same; replace `eth0` with your interface and open the file in Wireshark later:

```
sudo tcpdump -i eth0 -w bus.pcap udp port 6000
```

The gateway broadcasts, so any computer in its network hears the bus: no special switch and no access to the router are needed. One thing is not heard: what another program *sends* to the gateway, for example HDL's configuration software. The gateway does not repeat it, you see only the answers. To see both sides, run Wireshark on the computer where that program runs.

### Read a telegram

```
08:27:00     3.31  AC_CONTROL                 -> 3.21     01001714191919130101001900  number=1 room=23 …
time          from operation                     to       payload                     what it means
```

- **operation**: what kind of message it is. A name means that we know it, a number such as `0xDA44` that we do not decode it.
- **to**: one device, or `255.255` for everyone. A command goes to one device; the device that obeyed usually tells everyone.
- **payload**: the content, two characters for each byte, in hexadecimal: `64` is 100, `19` is 25. A calculator in programmer mode converts them.

The bytes before the payload are the same in every telegram and are described in [PROTOCOL.md](../PROTOCOL.md#transport).

### Learn what a signal means

The method is always the same: **change one thing, see which byte follows.**

1. **Listen to silence first.** Touch nothing for five minutes. What you see is the normal talk of the bus; you can ignore it later.
2. **Do one thing**, once, and write down the time and what you did: "08:27:00, study, setpoint from 24 to 25".
3. **Wait ten seconds, then do the next thing.** Two actions at once cannot be told apart.
4. **Repeat it** at least three times. What comes every time belongs to your action, the rest is chance.
5. **Compare the payloads** of two telegrams of the same operation. This is the setpoint of an AC unit going from 24 to 25 and then to 26 at the panel `3.31`:

   ```
   byte      0  1  2  3  4  5  6  7  8  9 10 11 12
   24 °C    01 00 17 14 18 19 19 13 01 01 00 18 00
   25 °C    01 00 17 14 19 19 19 13 01 01 00 19 00
   26 °C    01 00 17 14 1a 19 19 13 01 01 00 1a 00
                        ^^                   ^^
   ```

   Only bytes 4 and 11 move, and `18`, `19`, `1a` are 24, 25, 26. So both hold a setpoint. To tell them apart, change something else: switch to cooling, and byte 11 takes the value of byte 3. Byte 11 is the setpoint in force, 3 and 4 are the ones kept for cooling and heating.
6. **Try to prove yourself wrong.** Predict the bytes of the next action before you do it. One right guess is luck; three are knowledge.

A riddle to practise on. A room controller sends this once a minute, usually twice in a row; one of each pair is shown:

```
08:27:40      3.1  0xDA44                     -> 255.255  18050f081b2803
08:28:40      3.1  0xDA44                     -> 255.255  18050f081c2803
```

In decimal the first one is 24, 5, 15, 8, 27, 40, 3. Only the fifth byte grows, by one a minute. It is the clock: 15 May 2024, 08:27:40. The last byte is probably the day of the week: it was 0 on a Sunday, and that day is a Wednesday.

### Look at a recording again

Save this as `replay.py` in the folder of the project. It decodes a file made with `--save`, then counts who sent what, which quickly shows the operations nobody has explained yet:

```python
import collections
import sys

sys.path.insert(0, "tools")
import hdl_scan as scan
from hdl_bus.protocol import FrameError, decode

counts = collections.Counter()
for line in open(sys.argv[1]):
    at, _ip, data = line.split()
    try:
        telegram = decode(bytes.fromhex(data))
    except FrameError:
        continue  # not a telegram of the bus
    print(scan.telegram_line(scan.Heard(float(at), telegram)))
    counts[scan.bus_address(telegram.source), scan.opcode_name(telegram.opcode)] += 1
print()
for (address, operation), count in counts.most_common():
    print(f"{count:6}  {address:>7}  {operation}")
```

```
python3 replay.py evening.capture
```

### From a signal to an automation

- A button that switches a channel shows up in Home Assistant as that channel changing. Use the entity as the trigger; you need no telegram for it. A channel with nothing connected makes a free button.
- A button that causes only a telegram we do not decode cannot start an automation yet. Report it as below.

### Before you send anything

Listening is safe, sending is not. If you write a program of your own:

- Send only commands you saw a panel send and understand to the last byte, and only to a device you can see.
- **Do not try out unknown operation codes** to see what happens. Some may change the settings of a device, and we do not know which.
- Keep away from both relays of a [blind](#curtains-and-blinds-on-a-room-controller) and from the channels of [step 7](#channels-that-need-thought).
- The frame, a worked command and the pace the bus can bear are in [PROTOCOL.md](../PROTOCOL.md#a-command-byte-by-byte).

### Share what you found

Open [an issue](https://github.com/ARFARAR/hdl-buspro-ha/issues) with the model of the device, what you did, and the few lines that belong to it. **Do not publish a whole recording**: it holds the names of your rooms and shows when somebody is at home.

## 12. When something does not work

| What you see | What to do |
|---|---|
| `No Buspro gateway was heard`, or the same words when adding the integration | Is the gateway's network light on? Is the computer in the same network, not in a guest network? Allow UDP port 6000 in its firewall. Press a wall button while it listens: that makes the bus talk. If you know the gateway's address, add `--gateway` and the address |
| The tool finds the bus, Home Assistant does not | Home Assistant is in another network, or in a container without the host's network |
| `UDP port 6000 cannot be opened` | another program on that computer uses the port, an older HDL integration for one: remove it |
| The address found is not the one from step 3 | there are two gateways, or a program of the installer is running. Do not confirm; switch one of them off and try again |
| `Telegrams also came from …` | two gateways repeat each other's telegrams. Keep one |
| All entities became unavailable | the gateway is silent or has a new address. Check its power and step 4. If the address did change, remove the integration and add it again; copy your profile first |
| One device is unavailable | it did not answer twice and was not heard for two minutes. Use it at the wall: any telegram brings it back |
| A command ends with "did not confirm" | the device refused or the telegram was lost. Try again; an AC unit also refuses modes and temperatures that are not enabled in its own settings |
| "The bus refused the command" | *Allow control* is off, or the channel is under `protect` or `show`, or the mode does not fit the heat pump |
| Letters in a name are wrong | the names are read as Central European (cp1250). Rename the device in Home Assistant and tell us your region |
| Contacts of a dry-contact module are missing | they are shown only if the module reports them by itself; ours never did |

**Asking for help.** Open [an issue](https://github.com/ARFARAR/hdl-buspro-ha/issues) and attach the diagnostics: *Settings > Devices & services > HDL Buspro*, three dots, *Download diagnostics*. For a problem you can repeat, add the lines `--listen` prints while you repeat it. The diagnostics hold the names of your devices: look through them before you attach them.

## 13. Update, go back, remove

- **Update:** Home Assistant offers new versions like its other updates. Restart afterwards.
- **Go back:** untick *Allow control*, and the integration only watches. Your panels never depended on it.
- **Remove:** *Settings > Devices & services > HDL Buspro*, three dots, *Delete*; then remove it in the Marketplace, or delete the folder `custom_components/hdl_bus`. Nothing is ever written into the settings of your HDL devices, so there is nothing to undo there.

## 14. Words used here

| Word | Meaning |
|---|---|
| address | subnet and number of a device on the bus, `3.10`. Not an IP address |
| bus | the cable all HDL devices share |
| channel | one output of a relay, dimmer or room controller |
| entity | one thing in Home Assistant: a lamp, a temperature |
| gateway | the device that joins the bus and your network |
| level | 0 to 100 %: how far a channel is on. A relay knows 0 and 100 |
| profile | your description of what the bus does not tell |
| room controller, RCU | one box with many relays and dimmers |
| telegram | one message on the bus |
| type code | what a device says it is |
