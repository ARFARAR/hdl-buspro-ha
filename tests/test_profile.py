"""Contract of the `profile` core: what one installation adds to the integration, as the user writes it in
the options, read into values the shell can use.

    parse_profile(data) -> Profile      data: the mapping the YAML editor of the options gives, or None
    ProfileError(ValueError)            the message names the place in the profile
"""
import copy
import unittest

import tests  # noqa: F401  (registers the integration's pure packages)

from hdl_bus.catalog import FloorWiring, Platform
from hdl_bus.profile import Profile, ProfileError, parse_profile

RCU, SECOND_RCU, PANEL = (3, 1), (4, 1), (3, 31)
FULL = {
    "channels": {
        "3.1": {"switch": [30, 31], "inverted_switch": [33], "light": [44], "show": [34], "protect": [25, 26]},
        "4.1": {"switch": [25]},
    },
    "floor_heating": {
        "range": [18, 32],
        "floors": [{"panel": "3.31", "index": 0, "probe": "3.41", "relay": "3.1/37"},
                   {"panel": "3.31", "index": 1, "probe": "3.42", "relay": "3.1/38"}],
    },
    "ac": {"range": [17, 27], "followers": ["3.22"]},
    "heat_pump": {"relay": "3.1/36", "entity": "climate.heat_pump", "guard": ["3.23", "3.24"]},
}


def changed(*path, value):
    """FULL with the value at the path replaced."""
    data = copy.deepcopy(FULL)
    place = data
    for key in path[:-1]:
        place = place[key]
    place[path[-1]] = value
    return data


class DefaultTest(unittest.TestCase):
    """A house nobody described: nothing of a room controller is shown, nothing is guarded."""

    def test_no_profile_and_an_empty_one_are_the_default(self):
        self.assertEqual(parse_profile(None), Profile())
        self.assertEqual(parse_profile({}), Profile())
        self.assertEqual(dict(Profile().channels), {})
        self.assertEqual(dict(Profile().floors), {})
        self.assertEqual(Profile().protected, frozenset())
        self.assertIsNone(Profile().pump_relay)
        self.assertIsNone(Profile().pump_entity)

    def test_every_section_may_be_left_out(self):
        for section in FULL:
            data = {key: value for key, value in FULL.items() if key != section}
            self.assertIsInstance(parse_profile(data), Profile, section)


class FullTest(unittest.TestCase):
    def setUp(self):
        self.profile = parse_profile(FULL)

    def test_channels_keep_their_controller(self):
        """Channel 25 of one controller is a curtain relay, of the other a switch."""
        self.assertEqual(dict(self.profile.channels), {
            (RCU, 30): Platform.SWITCH, (RCU, 31): Platform.SWITCH, (RCU, 33): Platform.SWITCH,
            (RCU, 44): Platform.LIGHT, (RCU, 34): Platform.BINARY_SENSOR, (RCU, 36): Platform.SELECT,
            (RCU, 37): Platform.BINARY_SENSOR, (RCU, 38): Platform.BINARY_SENSOR,
            (SECOND_RCU, 25): Platform.SWITCH})
        self.assertEqual(self.profile.inverted, frozenset({(RCU, 33)}))

    def test_what_is_only_shown_is_never_commanded(self):
        self.assertEqual(self.profile.protected,
                         frozenset({(RCU, 25), (RCU, 26), (RCU, 34), (RCU, 37), (RCU, 38)}))

    def test_floors(self):
        self.assertEqual(dict(self.profile.floors), {
            (PANEL, 0): FloorWiring(probe=(3, 41), relay=(RCU, 37)),
            (PANEL, 1): FloorWiring(probe=(3, 42), relay=(RCU, 38))})
        self.assertEqual(self.profile.floor_range, (18, 32))

    def test_ac_and_heat_pump(self):
        self.assertEqual(self.profile.ac_range, (17, 27))
        self.assertEqual(self.profile.followers, frozenset({(3, 22)}))
        self.assertEqual(self.profile.pump_relay, (RCU, 36))
        self.assertEqual(self.profile.pump_entity, "climate.heat_pump")
        self.assertEqual(self.profile.guarded, frozenset({(3, 23), (3, 24)}))

    def test_the_profile_is_immutable(self):
        with self.assertRaises(TypeError):
            self.profile.channels[(RCU, 25)] = Platform.SWITCH


class RefusalTest(unittest.TestCase):
    def assert_refused(self, data, *words):
        with self.assertRaises(ProfileError) as caught:
            parse_profile(data)
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_an_address_written_as_a_number(self):
        """YAML reads 3.10 without quotes as the number 3.1: another device."""
        self.assert_refused(changed("ac", "followers", value=[3.1]), "ac.followers", "quotes")
        self.assert_refused(changed("channels", value={3.1: {"switch": [30]}}), "channels", "quotes")

    def test_a_broken_address_or_channel(self):
        for address in ("1", "1.2.3", "1.256", "a.b", "", None):
            self.assert_refused(changed("ac", "followers", value=[address]), "ac.followers")
        for relay in ("3.1", "3.1/0", "3.1/x", "3.1/256", 36):
            self.assert_refused(changed("heat_pump", "relay", value=relay), "heat_pump.relay")
        for channel in (0, 256, "5", 1.5, True):
            self.assert_refused(changed("channels", "3.1", "switch", value=[channel]), "channels.3.1.switch")

    def test_a_channel_with_two_roles(self):
        """Above all a relay of a curtain pair that is also a switch: both relays of a pair must never be on."""
        self.assert_refused(changed("channels", "3.1", "switch", value=[25]), "3.1/25")
        self.assert_refused(changed("channels", "3.1", "light", value=[30]), "3.1/30")
        self.assert_refused(changed("channels", "3.1", "switch", value=[37]), "3.1/37")
        self.assert_refused(changed("channels", "3.1", "switch", value=[36]), "3.1/36")

    def test_a_channel_listed_twice_in_one_role(self):
        self.assert_refused(changed("channels", "3.1", "switch", value=[30, 30]), "3.1/30")

    def test_a_floor_listed_twice(self):
        floors = FULL["floor_heating"]["floors"]
        self.assert_refused(changed("floor_heating", "floors", value=[floors[0], {**floors[1], "index": 0}]),
                            "floor_heating.floors", "3.31")

    def test_an_unknown_key(self):
        """A typo must not be a setting that silently does nothing."""
        self.assert_refused({**FULL, "chanels": {}}, "chanels")
        self.assert_refused(changed("channels", "3.1", value={"swich": [30]}), "channels.3.1", "swich")
        self.assert_refused(changed("ac", value={"min": 1}), "ac", "min")
        self.assert_refused(changed("floor_heating", "floors", value=[
            {**FULL["floor_heating"]["floors"][0], "colour": 1}]), "floor_heating.floors", "colour")

    def test_a_missing_key(self):
        self.assert_refused(changed("floor_heating", "floors", value=[{"panel": "3.31", "index": 0}]),
                            "floor_heating.floors", "probe")
        self.assert_refused(changed("heat_pump", value={"guard": ["3.23"]}), "heat_pump", "relay")

    def test_a_broken_range(self):
        for value in ([27, 17], [17], [17, 18, 19], ["17", 27], [17.5, 27], 17, [-1, 20], [0, 300]):
            self.assert_refused(changed("ac", "range", value=value), "ac.range")
            self.assert_refused(changed("floor_heating", "range", value=value), "floor_heating.range")

    def test_a_section_of_another_shape(self):
        for section in FULL:
            self.assert_refused({**FULL, section: "text"}, section)
        self.assert_refused("text")
        self.assert_refused(changed("ac", "followers", value="3.22"), "ac.followers")

    def test_a_broken_entity(self):
        for entity in ("heat_pump", "", 5):
            self.assert_refused(changed("heat_pump", "entity", value=entity), "heat_pump.entity")


if __name__ == "__main__":
    unittest.main()
