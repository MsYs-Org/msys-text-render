"""Bounded binary protocol for the short-lived Xft batch renderer."""

from __future__ import annotations

from dataclasses import dataclass
import re
import struct
from typing import Iterable


REQUEST_MAGIC = b"MTRQ0001"
RESPONSE_MAGIC = b"MTRS0001"
MAX_REQUESTS = 256
MAX_TEXT_BYTES = 4096
MAX_TOTAL_TEXT_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 40 * 1024 * 1024
_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
_REQUEST_FIXED = struct.Struct(">HBBIII")
_RESPONSE_FIXED = struct.Struct(">HHIIiII")


class ProtocolError(ValueError):
    pass


@dataclass(frozen=True)
class WireRequest:
    text: str
    pixels: int
    bold: bool
    foreground: str
    background: str


@dataclass(frozen=True)
class WireResponse:
    status: int
    error: str
    width: int
    height: int
    advance: int
    ppm: bytes


def _color_value(value: str) -> int:
    if not isinstance(value, str) or _COLOR.fullmatch(value) is None:
        raise ProtocolError("color must be #RRGGBB")
    return int(value[1:], 16)


def _text_bytes(text: str) -> bytes:
    if not isinstance(text, str) or not text:
        raise ProtocolError("text must be a non-empty string")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in text):
        raise ProtocolError("text must be a single printable line")
    try:
        encoded = text.encode("utf-8", "strict")
    except UnicodeError as exc:
        raise ProtocolError("text must be valid Unicode") from exc
    if not 1 <= len(encoded) <= MAX_TEXT_BYTES:
        raise ProtocolError("UTF-8 text is too large")
    return encoded


def encode_requests(requests: Iterable[WireRequest]) -> bytes:
    values = tuple(requests)
    if not 1 <= len(values) <= MAX_REQUESTS:
        raise ProtocolError("batch must contain 1..256 requests")
    frames: list[bytes] = []
    total_text = 0
    for request in values:
        if isinstance(request.pixels, bool) or not 6 <= request.pixels <= 96:
            raise ProtocolError("pixels must be an integer in 6..96")
        text = _text_bytes(request.text)
        total_text += len(text)
        if total_text > MAX_TOTAL_TEXT_BYTES:
            raise ProtocolError("batch UTF-8 payload is too large")
        frames.append(
            _REQUEST_FIXED.pack(
                request.pixels,
                int(bool(request.bold)),
                0,
                _color_value(request.foreground),
                _color_value(request.background),
                len(text),
            )
            + text
        )
    return REQUEST_MAGIC + struct.pack(">I", len(values)) + b"".join(frames)


def decode_responses(data: bytes, expected_count: int) -> tuple[WireResponse, ...]:
    if not isinstance(data, bytes) or len(data) > MAX_RESPONSE_BYTES:
        raise ProtocolError("response exceeds the bounded byte limit")
    if len(data) < 12 or data[:8] != RESPONSE_MAGIC:
        raise ProtocolError("invalid response header")
    count = struct.unpack_from(">I", data, 8)[0]
    if count != expected_count or not 1 <= count <= MAX_REQUESTS:
        raise ProtocolError("response count does not match request count")
    offset = 12
    responses: list[WireResponse] = []
    for _index in range(count):
        if len(data) - offset < _RESPONSE_FIXED.size:
            raise ProtocolError("truncated response metadata")
        status, error_length, width, height, advance, ppm_length, reserved = (
            _RESPONSE_FIXED.unpack_from(data, offset)
        )
        offset += _RESPONSE_FIXED.size
        if reserved != 0 or error_length > 4096:
            raise ProtocolError("invalid response metadata")
        payload_length = error_length + ppm_length
        if payload_length > len(data) - offset:
            raise ProtocolError("truncated response payload")
        error_bytes = data[offset : offset + error_length]
        offset += error_length
        ppm = data[offset : offset + ppm_length]
        offset += ppm_length
        try:
            error = error_bytes.decode("utf-8", "strict")
        except UnicodeError as exc:
            raise ProtocolError("renderer error is not UTF-8") from exc
        if status == 0:
            if error or not (1 <= width <= 4096 and 1 <= height <= 512):
                raise ProtocolError("invalid success metadata")
            expected_header = f"P6\n{width} {height}\n255\n".encode("ascii")
            if not ppm.startswith(expected_header) or (
                len(ppm) != len(expected_header) + width * height * 3
            ):
                raise ProtocolError("invalid PPM result")
        elif not error or ppm or width or height:
            raise ProtocolError("invalid error result")
        responses.append(WireResponse(status, error, width, height, advance, ppm))
    if offset != len(data):
        raise ProtocolError("trailing response bytes")
    return tuple(responses)


__all__ = [
    "MAX_REQUESTS",
    "ProtocolError",
    "WireRequest",
    "WireResponse",
    "decode_responses",
    "encode_requests",
]
