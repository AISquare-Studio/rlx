"""AWS's event-stream framing, which ConverseStream answers in, decoded and checked.

A frame read wrong is a reply Claude Code never sees, or worse, half of one taken for the
whole: both CRCs are checked, a length out of bounds ends the stream, and a stream cut inside
a frame is an error, never a quiet end.
"""

from __future__ import annotations

import io
import struct
from collections.abc import Iterator

import pytest

from aisquare.services.bedrock_bridge import eventstream
from tests import bedrock_fake


@pytest.fixture(autouse=True)
def _threads_given_back() -> Iterator[None]:
    yield from bedrock_fake.threads_given_back()


def _one(headers: dict[str, eventstream.HeaderValue], payload: bytes = b"{}") -> bytes:
    return eventstream.encode(headers, payload)


def test_a_message_round_trips_with_every_header_type_the_encoder_writes() -> None:
    headers: dict[str, eventstream.HeaderValue] = {
        ":event-type": "contentBlockDelta",
        ":message-type": "event",
        "flag-on": True,
        "flag-off": False,
        "count": -7,
        "blob": b"\x00\x01",
    }
    found = eventstream.decode(_one(headers, b'{"a":1}'))
    assert found.headers == headers
    assert found.payload == b'{"a":1}'
    assert found.event_type == "contentBlockDelta"
    assert found.message_type == "event"


def test_the_header_types_the_encoder_does_not_write_are_read_too() -> None:
    import uuid as uuid_

    raw = bytearray()
    for name, kind, value in (
        (b"b", 2, struct.pack(">b", -2)),
        (b"s", 3, struct.pack(">h", 300)),
        (b"n", 3, struct.pack(">h", -300)),
        (b"i", 4, struct.pack(">i", -70000)),
        (b"l", 5, struct.pack(">q", 2**40)),
        (b"m", 5, struct.pack(">q", -(2**40))),
        (b"t", 8, struct.pack(">q", 1_700_000_000_000)),
        (b"u", 9, uuid_.UUID(int=1).bytes),
    ):
        raw += bytes([len(name)]) + name + bytes([kind]) + value
    total = 12 + len(raw) + 4
    prelude = struct.pack(">II", total, len(raw))
    import zlib

    prelude += struct.pack(">I", zlib.crc32(prelude))
    body = prelude + bytes(raw)
    message = body + struct.pack(">I", zlib.crc32(body))
    found = eventstream.decode(message).headers
    assert found == {
        "b": -2,
        "s": 300,
        "n": -300,
        "i": -70000,
        "l": 2**40,
        "m": -(2**40),
        "t": 1_700_000_000_000,
        "u": str(uuid_.UUID(int=1)),
    }


def test_several_messages_are_read_off_a_stream_in_pieces_of_any_size() -> None:
    frames = b"".join(_one({":event-type": f"e{n}"}, str(n).encode()) for n in range(5))
    stream = io.BytesIO(frames)

    def trickle(size: int) -> bytes:
        return stream.read(min(size, 3))

    found = list(eventstream.messages(trickle))
    assert [m.event_type for m in found] == ["e0", "e1", "e2", "e3", "e4"]
    assert [m.payload for m in found] == [b"0", b"1", b"2", b"3", b"4"]


def test_a_stream_that_ends_between_messages_ends_cleanly() -> None:
    assert list(eventstream.messages(io.BytesIO(b"").read)) == []


def test_a_stream_cut_inside_a_message_is_an_error_not_an_end() -> None:
    whole = _one({":event-type": "x"}, b"payload")
    with pytest.raises(eventstream.FrameError, match="ended inside"):
        list(eventstream.messages(io.BytesIO(whole[:-3]).read))


def test_a_prelude_whose_crc_does_not_match_is_refused() -> None:
    whole = bytearray(_one({":event-type": "x"}))
    whole[8] ^= 0xFF
    with pytest.raises(eventstream.FrameError, match="prelude"):
        eventstream.decode(bytes(whole))


def test_a_message_whose_crc_does_not_match_is_refused() -> None:
    whole = bytearray(_one({":event-type": "x"}, b"payload"))
    whole[-6] ^= 0x01
    with pytest.raises(eventstream.FrameError, match="message whose CRC"):
        eventstream.decode(bytes(whole))


def test_a_length_out_of_bounds_ends_the_stream() -> None:
    prelude = struct.pack(">II", eventstream.MAX_MESSAGE_BYTES + 1, 0)
    import zlib

    prelude += struct.pack(">I", zlib.crc32(prelude))
    with pytest.raises(eventstream.FrameError, match="out of bounds"):
        list(eventstream.messages(io.BytesIO(prelude + b"\x00" * 64).read))


def test_a_header_of_an_unknown_type_is_refused() -> None:
    raw = bytes([1]) + b"h" + bytes([42])
    total = 12 + len(raw) + 4
    import zlib

    prelude = struct.pack(">II", total, len(raw))
    prelude += struct.pack(">I", zlib.crc32(prelude))
    body = prelude + raw
    with pytest.raises(eventstream.FrameError, match="unknown type"):
        eventstream.decode(body + struct.pack(">I", zlib.crc32(body)))


def test_an_exception_message_names_its_type() -> None:
    found = eventstream.decode(
        _one({":message-type": "exception", ":exception-type": "throttlingException"})
    )
    assert found.message_type == "exception"
    assert found.exception_type == "throttlingException"
