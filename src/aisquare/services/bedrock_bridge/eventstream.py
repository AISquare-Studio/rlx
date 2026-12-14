"""AWS's binary event-stream framing (``application/vnd.amazon.eventstream``), decoded.

ConverseStream answers in it, not in server-sent events. One message is::

    total length   uint32, big-endian (the whole message, these 4 bytes included)
    headers length uint32, big-endian
    prelude CRC    uint32: CRC-32 of the 8 bytes above
    headers        name length (1 byte), name (UTF-8), value type (1 byte), value
    payload        total - headers - 16 bytes (JSON for Converse)
    message CRC    uint32: CRC-32 of everything before it

Both CRCs are checked; a message that fails either, or is longer than
:data:`MAX_MESSAGE_BYTES`, ends the stream with :class:`FrameError`.
"""

from __future__ import annotations

import struct
import uuid
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Final

MAX_MESSAGE_BYTES: Final = 16 * 1024 * 1024
"""No Converse event comes near this; a length past it is a broken stream, not a message."""

PRELUDE_BYTES: Final = 12
CRC_BYTES: Final = 4

HeaderValue = bool | int | bytes | str


class FrameError(ValueError):
    """A message that is not one: a CRC that does not match, a length out of bounds, a header
    of an unknown type, or a stream cut inside a message."""


@dataclass(frozen=True)
class Message:
    headers: dict[str, HeaderValue]
    payload: bytes

    @property
    def message_type(self) -> str:
        return str(self.headers.get(":message-type", ""))

    @property
    def event_type(self) -> str:
        return str(self.headers.get(":event-type", ""))

    @property
    def exception_type(self) -> str:
        return str(self.headers.get(":exception-type", "") or self.headers.get(":error-code", ""))


def _headers(data: bytes) -> dict[str, HeaderValue]:
    headers: dict[str, HeaderValue] = {}
    at = 0
    try:
        while at < len(data):
            size = data[at]
            name = data[at + 1 : at + 1 + size].decode("utf-8")
            at += 1 + size
            kind = data[at]
            at += 1
            value: HeaderValue
            if kind == 0:
                value = True
            elif kind == 1:
                value = False
            elif kind == 2:
                (value,) = struct.unpack_from(">b", data, at)
                at += 1
            elif kind == 3:
                (value,) = struct.unpack_from(">h", data, at)
                at += 2
            elif kind == 4:
                (value,) = struct.unpack_from(">i", data, at)
                at += 4
            elif kind in (5, 8):  # a long, or a timestamp in milliseconds
                (value,) = struct.unpack_from(">q", data, at)
                at += 8
            elif kind in (6, 7):  # bytes, or a string
                (length,) = struct.unpack_from(">H", data, at)
                at += 2
                raw = data[at : at + length]
                if len(raw) != length:
                    raise FrameError("a header value runs past its headers")
                value = raw.decode("utf-8") if kind == 7 else raw
                at += length
            elif kind == 9:
                value = str(uuid.UUID(bytes=data[at : at + 16]))
                at += 16
            else:
                raise FrameError(f"a header of unknown type {kind}")
            headers[name] = value
    except (IndexError, struct.error, UnicodeDecodeError, ValueError) as exc:
        if isinstance(exc, FrameError):
            raise
        raise FrameError("headers that cannot be read") from None
    return headers


def decode(message: bytes) -> Message:
    """One whole message (prelude to CRC) decoded; :class:`FrameError` if it is not one."""
    if len(message) < PRELUDE_BYTES + CRC_BYTES:
        raise FrameError("a message shorter than its prelude")
    total, headers_length, prelude_crc = struct.unpack_from(">III", message, 0)
    if total != len(message):
        raise FrameError("a message whose length is not its prelude's")
    if zlib.crc32(message[:8]) != prelude_crc:
        raise FrameError("a prelude whose CRC does not match")
    (message_crc,) = struct.unpack_from(">I", message, total - CRC_BYTES)
    if zlib.crc32(message[: total - CRC_BYTES]) != message_crc:
        raise FrameError("a message whose CRC does not match")
    start = PRELUDE_BYTES
    if start + headers_length > total - CRC_BYTES:
        raise FrameError("headers longer than their message")
    headers = _headers(message[start : start + headers_length])
    payload = message[start + headers_length : total - CRC_BYTES]
    return Message(headers, payload)


def messages(read: Callable[[int], bytes]) -> Iterator[Message]:
    """Each message ``read`` (a stream's ``read(n)``) yields, until it ends cleanly between
    two messages. :class:`FrameError` when it ends inside one or a message is broken."""
    while True:
        prelude = _exactly(read, PRELUDE_BYTES, allow_end=True)
        if not prelude:
            return
        total, _, _ = struct.unpack(">III", prelude)
        if not PRELUDE_BYTES + CRC_BYTES <= total <= MAX_MESSAGE_BYTES:
            raise FrameError(f"a message length out of bounds ({total})")
        rest = _exactly(read, total - PRELUDE_BYTES, allow_end=False)
        yield decode(prelude + rest)


def _exactly(read: Callable[[int], bytes], size: int, *, allow_end: bool) -> bytes:
    chunks: list[bytes] = []
    have = 0
    while have < size:
        chunk = read(size - have)
        if not chunk:
            if allow_end and have == 0:
                return b""
            raise FrameError("the stream ended inside a message")
        chunks.append(chunk)
        have += len(chunk)
    return b"".join(chunks)


def encode(headers: dict[str, HeaderValue], payload: bytes) -> bytes:
    """One message of ``headers`` (strings, bytes, booleans and 32-bit ints) and ``payload``:
    what the tests' fake Bedrock sends, and so the decoder's inverse."""
    packed = bytearray()
    for name, value in headers.items():
        raw_name = name.encode("utf-8")
        packed += bytes([len(raw_name)]) + raw_name
        if value is True:
            packed += b"\x00"
        elif value is False:
            packed += b"\x01"
        elif isinstance(value, int):
            packed += b"\x04" + struct.pack(">i", value)
        elif isinstance(value, bytes):
            packed += b"\x06" + struct.pack(">H", len(value)) + value
        else:
            raw = str(value).encode("utf-8")
            packed += b"\x07" + struct.pack(">H", len(raw)) + raw
    total = PRELUDE_BYTES + len(packed) + len(payload) + CRC_BYTES
    prelude = struct.pack(">II", total, len(packed))
    prelude += struct.pack(">I", zlib.crc32(prelude))
    body = prelude + bytes(packed) + payload
    return body + struct.pack(">I", zlib.crc32(body))
