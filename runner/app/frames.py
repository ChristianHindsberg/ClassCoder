"""Splits Docker's multiplexed attach stream into stdout and stderr text.

Without a TTY, Docker prefixes every chunk with an 8-byte header: one byte for the stream
(1 = stdout, 2 = stderr), three zero bytes, then the payload length as a big-endian uint32.
Chunks can be split anywhere by the transport, including inside a header or a UTF-8 character.
"""

import codecs
import struct

HEADER_SIZE = 8
STREAM_NAMES = {1: "stdout", 2: "stderr"}


class FrameParser:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data: bytes) -> list[tuple[str, bytes]]:
        """Returns the complete frames found so far as (stream name, payload) pairs."""
        self.buffer.extend(data)
        frames = []
        while len(self.buffer) >= HEADER_SIZE:
            stream_id, length = struct.unpack(">BxxxL", self.buffer[:HEADER_SIZE])
            if len(self.buffer) < HEADER_SIZE + length:
                break
            payload = bytes(self.buffer[HEADER_SIZE : HEADER_SIZE + length])
            del self.buffer[: HEADER_SIZE + length]
            # Stream 0 would be stdin echo; anything unknown is treated as stderr.
            frames.append((STREAM_NAMES.get(stream_id, "stderr"), payload))
        return frames


class OutputDecoder:
    """Incremental UTF-8 decoding per stream, so characters split across frames survive."""

    def __init__(self):
        self.decoders = {
            name: codecs.getincrementaldecoder("utf-8")(errors="replace") for name in STREAM_NAMES.values()
        }

    def decode(self, stream: str, data: bytes) -> str:
        return self.decoders[stream].decode(data)

    def flush(self) -> list[tuple[str, str]]:
        leftovers = []
        for stream, decoder in self.decoders.items():
            text = decoder.decode(b"", final=True)
            if text:
                leftovers.append((stream, text))
        return leftovers
