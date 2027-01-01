"""What protocol.frame promises: `encode(decode(d)) == d` byte for byte and `decode(encode(t)) == t`; a
datagram with a wrong header, start mark, length or CRC raises FrameError, nothing is repaired silently.

Every hex literal is a whole frame in the layout of a live bus, with invented addresses and values. The
CRCs were computed by a separate bitwise routine, so `encode` and `decode` are not only checked against
each other.
"""
import binascii
import unittest

from tests.synthetic_house import HEARD, heard_datagrams

from protocol import FrameError, Opcode, Telegram, decode, encode

GATEWAY_IP = bytes([192, 0, 2, 32])  # documentation addresses (RFC 5737)
OUR_IP = bytes([192, 0, 2, 15])
# Discovery request from bus address 253.254.
DISCOVERY_REQUEST = bytes.fromhex(
    "c000020f48444c4d495241434c45aaaa0bfdfefffe000effffa00d")
# AC controller 1.61 broadcasting its status block.
AC_BROADCAST = bytes.fromhex(
    "c000022048444c4d495241434c45aaaa18013d0ee5193bffff"
    "01001716171519200101001700351a")
# Room controller 3.1 telling the time: an operation without a name in Opcode.
DATE_TIME = bytes.fromhex(
    "c000022048444c4d495241434c45aaaa1203010e16da44ffff180107030405002011")
FIXED_FRAMES = {
    "discovery request": DISCOVERY_REQUEST,
    "AC block": AC_BROADCAST,
    "date and time": DATE_TIME,
    "channel levels": bytes.fromhex("c000022048444c4d495241434c45aaaa0e013201ec0034fdfe0200647937"),
    "channel control reply": bytes.fromhex(
        "c000022048444c4d495241434c45aaaa15013201ec0032ffff02f86400000000000000f65d"),
    "channel name": bytes.fromhex(
        "c000022048444c4d495241434c45aaaa20013201ecf00ffdfe"
        "01a3f3649f206c616d7000000000000000000000008599"),
    "temperature": bytes.fromhex("c000022048444c4d495241434c45aaaa11012808e9e3e8fdfe0117d8a3b841ed51"),
    "curtain status": bytes.fromhex("c000022048444c4d495241434c45aaaa0f013302c9e3e3fdfe0201000034d3"),
    "dry contact": bytes.fromhex("c000022048444c4d495241434c45aaaa0e013201ec15cfffff01030167c2"),
    "floor heating status": bytes.fromhex(
        "c000022048444c4d495241434c45aaaa17012808e91947fffff80001011a191919000001003d67"),
}


class DecodeTest(unittest.TestCase):
    def test_fields_of_a_request(self):
        telegram = decode(DISCOVERY_REQUEST)
        self.assertEqual(telegram, Telegram(
            sender_ip=OUR_IP, source=(253, 254),
            device_type=0xFFFE, opcode=Opcode.DISCOVERY, target=(255, 255),
            payload=b""))

    def test_fields_of_a_broadcast(self):
        telegram = decode(AC_BROADCAST)
        self.assertEqual(telegram.sender_ip, GATEWAY_IP)
        self.assertEqual(telegram.source, (1, 61))
        self.assertEqual(telegram.device_type, 0x0EE5)
        self.assertEqual(telegram.opcode, Opcode.AC_CONTROL_REPLY)
        self.assertEqual(telegram.target, (255, 255))
        self.assertEqual(telegram.payload,
                         bytes.fromhex("01001716171519200101001700"))

    def test_known_opcode_becomes_an_enum_member(self):
        self.assertIs(decode(AC_BROADCAST).opcode, Opcode.AC_CONTROL_REPLY)

    def test_decode_inverts_encode(self):
        telegram = Telegram(
            sender_ip=OUR_IP, source=(253, 254),
            device_type=0xFFFE, opcode=Opcode.READ_AC, target=(3, 21),
            payload=bytes([1]))
        self.assertEqual(decode(encode(telegram)), telegram)

    def test_unknown_opcode_is_kept_as_number(self):
        self.assertEqual(decode(DATE_TIME).opcode, 0xDA44)

    def test_the_crc_does_not_cover_the_sender_ip(self):
        self.assertEqual(decode(GATEWAY_IP + DISCOVERY_REQUEST[4:]).sender_ip, GATEWAY_IP)

    def test_every_fixed_frame_survives_a_round_trip(self):
        for name, datagram in FIXED_FRAMES.items():
            with self.subTest(name):
                self.assertEqual(encode(decode(datagram)), datagram)

    def test_every_frame_of_the_synthetic_house_survives_a_round_trip(self):
        for telegram, datagram in zip(HEARD, heard_datagrams(), strict=True):
            self.assertEqual(decode(datagram), telegram)
            self.assertEqual(encode(decode(datagram)), datagram)


class EncodeTest(unittest.TestCase):
    def test_builds_the_discovery_request(self):
        telegram = Telegram(
            sender_ip=OUR_IP, source=(253, 254),
            device_type=0xFFFE, opcode=Opcode.DISCOVERY, target=(255, 255),
            payload=b"")
        self.assertEqual(encode(telegram), DISCOVERY_REQUEST)

    def test_rejects_a_field_out_of_range(self):
        broken = Telegram(
            sender_ip=OUR_IP, source=(256, 0),
            device_type=0xFFFE, opcode=Opcode.DISCOVERY, target=(255, 255),
            payload=b"")
        with self.assertRaises(FrameError):
            encode(broken)

    def test_rejects_a_payload_longer_than_the_length_byte_can_say(self):
        too_long = Telegram(
            sender_ip=OUR_IP, source=(253, 254),
            device_type=0xFFFE, opcode=Opcode.DISCOVERY, target=(255, 255),
            payload=bytes(245))
        with self.assertRaises(FrameError):
            encode(too_long)


class RejectTest(unittest.TestCase):
    def assert_rejected(self, datagram):
        with self.assertRaises(FrameError):
            decode(datagram)

    def test_wrong_crc(self):
        self.assert_rejected(AC_BROADCAST[:-1] + bytes([AC_BROADCAST[-1] ^ 1]))

    def test_corrupted_payload(self):
        corrupted = bytearray(AC_BROADCAST)
        corrupted[27] ^= 0x01
        self.assert_rejected(bytes(corrupted))

    def test_wrong_header(self):
        self.assert_rejected(AC_BROADCAST.replace(b"HDLMIRACLE", b"HDLMIRACLX"))

    def test_wrong_start_mark(self):
        corrupted = bytearray(AC_BROADCAST)
        corrupted[14] = 0xAB
        self.assert_rejected(bytes(corrupted))

    def test_truncated(self):
        self.assert_rejected(AC_BROADCAST[:-3])
        self.assert_rejected(AC_BROADCAST[:10])
        self.assert_rejected(b"")

    def test_length_byte_below_the_fixed_fields(self):
        # header and mark, then a length of 3 with a CRC that is right for it
        body = bytes([3])
        crc = binascii.crc_hqx(body, 0).to_bytes(2, "big")
        self.assert_rejected(AC_BROADCAST[:16] + body + crc)

    def test_trailing_bytes_after_the_crc(self):
        self.assert_rejected(AC_BROADCAST + b"\x00")


if __name__ == "__main__":
    unittest.main()
