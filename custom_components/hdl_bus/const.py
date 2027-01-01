"""Every value the Home Assistant shell uses, each with its reason. What differs from house to house is not
here: the user writes it in the options, see `profile`."""
from .catalog import AcMode

DOMAIN = "hdl_bus"  # the integration's domain
CONF_GATEWAY = "gateway"  # config entry key of the gateway IP the user confirmed
CONF_CONTROL = "control"  # option: commands may go to the bus
CONF_PROFILE = "profile"  # option: the wiring of the house, a mapping `parse_profile` reads
CONTROL_DEFAULT = False  # nothing is switched in a house until its user allows it

LISTEN_HOST = "0.0.0.0"  # every interface: the gateway broadcasts each bus telegram to the LAN
BUS_PORT = 6000  # UDP port the gateway sends from and listens on, PROTOCOL.md
OWN_ADDRESS = (253, 254)  # our address on the bus: the one HDL Buspro Setup Tool uses by default
OWN_TYPE = 0xFFFE  # type code we send as, PROTOCOL.md
SEND_PAUSE = 0.3  # seconds between two of our sends, measured on a live bus
REPLY_TIMEOUT = 1.5  # seconds a request waits for its reply; on a live bus replies came within 0.85 s
RECONCILE_INTERVAL = 300.0  # seconds between two rounds of state reads: a safety net, changes arrive by themselves
SILENCE_LIMIT = 120.0  # a device heard this recently stays available when a read gets no reply
SCANS = 3  # discovery requests once the gateway is known: the replies to one collide and some are lost
SCAN_GAP = 1.3  # seconds between two discovery requests: the replies to one have ended by then
TICK = 0.05  # seconds between two Tick events: well under the send pause, so the queue keeps its pace

GATEWAY_SILENCE = 30.0  # gateway silent this long: forgotten by the search, entities unavailable; ~5 telegrams/s
SEARCH_SECONDS = 10.0  # longest search for the gateway during setup; it is normally heard within a second
SEARCH_POLL = 0.1  # seconds between two looks at whether the search heard a gateway
WATCH_SECONDS = 10.0  # how often the gateway's silence and the unrecognized devices are looked at

FLOOR_TEMP_STEP = 1  # the panel's setpoint byte holds whole degrees
AC_TEMP_STEP = 1  # the AC block's setpoint bytes hold whole degrees

HEAT_PUMP_MODES = ("heating", "cooling")  # option of the changeover relay off and of the relay on, as `bus` reads it
GUARD_PAUSE = 30.0  # seconds between two corrections of one unit: a refused one is two telegrams, the bus carries about five a second
PUMP_STATES = {"heat": AcMode.HEAT.value, "cool": AcMode.COOL.value}  # states of the pump's entity that tell a mode; no other does
PUMP_CONFLICT_NOTIFICATION = f"{DOMAIN}_pump_conflict"  # id of the notification that the relay and the pump disagree

LEVEL_OFF = 0  # bus level of a channel switched off
LEVEL_ON = 100  # bus level of a channel switched fully on; levels are percent
BRIGHTNESS_MAX = 255  # Home Assistant brightness of a light at full level
BUS_STATE_ATTRIBUTE = "bus_state"  # cover attribute with the raw curtain state byte: its meaning is not verified
