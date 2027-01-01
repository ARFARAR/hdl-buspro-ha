"""Buspro telegram inside a UDP datagram: layout, CRC, decode and encode."""
import binascii
import dataclasses

from .opcodes import Opcode

HEADER = b"HDLMIRACLE"  # ASCII tag every Buspro-over-UDP datagram carries after the sender IP
START_MARK = b"\xaa\xaa"  # start-of-telegram mark right before the length byte
BYTE_ORDER = "big"  # two-byte fields go high byte first
CRC_SEED = 0  # CRC-16/XMODEM starts from zero

SENDER_IP_SIZE = 4  # IPv4 address of the sender
BYTE_SIZE = 1  # one-byte fields: length, subnet, device number
WORD_SIZE = 2  # two-byte fields: device type, opcode
ADDRESS_SIZE = 2  # a bus address is a subnet byte and a device byte
CRC_SIZE = 2  # CRC-16 at the end of the telegram

HEADER_OFFSET = SENDER_IP_SIZE
START_MARK_OFFSET = HEADER_OFFSET + len(HEADER)
LENGTH_OFFSET = START_MARK_OFFSET + len(START_MARK)
SOURCE_OFFSET = LENGTH_OFFSET + BYTE_SIZE
DEVICE_TYPE_OFFSET = SOURCE_OFFSET + ADDRESS_SIZE
OPCODE_OFFSET = DEVICE_TYPE_OFFSET + WORD_SIZE
TARGET_OFFSET = OPCODE_OFFSET + WORD_SIZE
PAYLOAD_OFFSET = TARGET_OFFSET + ADDRESS_SIZE
# The length byte counts itself, the fixed fields, the payload and the CRC.
FIXED_LENGTH = PAYLOAD_OFFSET - LENGTH_OFFSET + CRC_SIZE


class FrameError(ValueError):
    """A datagram that is not a valid Buspro telegram, or a telegram that cannot be encoded."""


@dataclasses.dataclass(frozen=True)
class Telegram:
    sender_ip: bytes
    source: tuple[int, int]
    device_type: int
    opcode: int
    target: tuple[int, int]
    payload: bytes


def decode(datagram: bytes) -> Telegram:
    """Telegram of a datagram; FrameError unless header, mark, length and CRC are right."""
    if datagram[HEADER_OFFSET:START_MARK_OFFSET] != HEADER:
        raise FrameError(f"datagram has no {HEADER!r} header: {datagram.hex()}")
    if datagram[START_MARK_OFFSET:LENGTH_OFFSET] != START_MARK:
        raise FrameError(f"datagram has no start mark: {datagram.hex()}")
    if len(datagram) <= LENGTH_OFFSET:
        raise FrameError(f"datagram ends before the length byte: {datagram.hex()}")
    length = datagram[LENGTH_OFFSET]
    if length < FIXED_LENGTH:
        raise FrameError(f"length byte {length} is below {FIXED_LENGTH}: {datagram.hex()}")
    if len(datagram) != LENGTH_OFFSET + length:
        raise FrameError(f"length byte {length} does not match the datagram: {datagram.hex()}")
    body = datagram[LENGTH_OFFSET:-CRC_SIZE]
    if binascii.crc_hqx(body, CRC_SEED).to_bytes(CRC_SIZE, BYTE_ORDER) != datagram[-CRC_SIZE:]:
        raise FrameError(f"CRC does not match: {datagram.hex()}")
    opcode = int.from_bytes(datagram[OPCODE_OFFSET:TARGET_OFFSET], BYTE_ORDER)
    return Telegram(
        sender_ip=datagram[:HEADER_OFFSET],
        source=tuple(datagram[SOURCE_OFFSET:DEVICE_TYPE_OFFSET]),
        device_type=int.from_bytes(datagram[DEVICE_TYPE_OFFSET:OPCODE_OFFSET], BYTE_ORDER),
        opcode=Opcode(opcode) if opcode in Opcode else opcode,
        target=tuple(datagram[TARGET_OFFSET:PAYLOAD_OFFSET]),
        payload=datagram[PAYLOAD_OFFSET:-CRC_SIZE],
    )


def encode(telegram: Telegram) -> bytes:
    """Datagram of a telegram; FrameError if a field does not fit its bytes."""
    if len(telegram.sender_ip) != SENDER_IP_SIZE:
        raise FrameError(f"sender IP {telegram.sender_ip!r} is not {SENDER_IP_SIZE} bytes")
    body = (
        _pack(FIXED_LENGTH + len(telegram.payload), BYTE_SIZE, "telegram length")
        + _address(telegram.source, "source")
        + _pack(telegram.device_type, WORD_SIZE, "device type")
        + _pack(telegram.opcode, WORD_SIZE, "opcode")
        + _address(telegram.target, "target")
        + telegram.payload
    )
    crc = binascii.crc_hqx(body, CRC_SEED).to_bytes(CRC_SIZE, BYTE_ORDER)
    return bytes(telegram.sender_ip) + HEADER + START_MARK + body + crc


def _address(address: tuple[int, int], name: str) -> bytes:
    if len(address) != ADDRESS_SIZE:
        raise FrameError(f"{name} {address!r} is not a subnet and device pair")
    return b"".join(_pack(part, BYTE_SIZE, name) for part in address)


def _pack(value: int, size: int, name: str) -> bytes:
    try:
        return value.to_bytes(size, BYTE_ORDER)
    except OverflowError as error:
        raise FrameError(f"{name} {value} does not fit in {size} byte(s)") from error
