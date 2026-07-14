from __future__ import annotations

import struct
import unittest

from msys_text_render.protocol import (
    ProtocolError,
    WireRequest,
    decode_responses,
    encode_requests,
)


def success_response(ppm: bytes, width: int, height: int, advance: int) -> bytes:
    metadata = struct.pack(">HHIIiII", 0, 0, width, height, advance, len(ppm), 0)
    return b"MTRS0001" + struct.pack(">I", 1) + metadata + ppm


class ProtocolTests(unittest.TestCase):
    def test_request_is_bounded_big_endian_and_utf8(self) -> None:
        payload = encode_requests(
            [WireRequest("\u8bbe\u7f6e", 14, True, "#112233", "#AABBCC")]
        )
        self.assertEqual(payload[:8], b"MTRQ0001")
        self.assertEqual(struct.unpack_from(">I", payload, 8)[0], 1)
        pixels, weight, flags, foreground, background, length = struct.unpack_from(
            ">HBBIII", payload, 12
        )
        self.assertEqual((pixels, weight, flags), (14, 1, 0))
        self.assertEqual((foreground, background), (0x112233, 0xAABBCC))
        self.assertEqual(payload[28:], "\u8bbe\u7f6e".encode())
        self.assertEqual(length, len(payload[28:]))

    def test_request_rejects_boundaries_and_control_text(self) -> None:
        valid = dict(pixels=14, bold=False, foreground="#000000", background="#FFFFFF")
        for text in ("", "line\nbreak", "bad\x00text", "x" * 4097):
            with self.subTest(text=repr(text)), self.assertRaises(ProtocolError):
                encode_requests([WireRequest(text=text, **valid)])
        for pixels in (5, 97, True):
            with self.subTest(pixels=pixels), self.assertRaises(ProtocolError):
                encode_requests([WireRequest("ok", pixels, False, "#000000", "#FFFFFF")])
        with self.assertRaises(ProtocolError):
            encode_requests([WireRequest("ok", 14, False, "red", "#FFFFFF")])
        with self.assertRaises(ProtocolError):
            encode_requests([])

    def test_response_round_trip_validates_ppm_and_metadata(self) -> None:
        ppm = b"P6\n2 1\n255\n" + bytes((1, 2, 3, 4, 5, 6))
        response = decode_responses(success_response(ppm, 2, 1, 2), 1)[0]
        self.assertEqual((response.width, response.height, response.advance), (2, 1, 2))
        self.assertEqual(response.ppm, ppm)

    def test_response_rejects_truncation_mismatch_and_trailing_bytes(self) -> None:
        ppm = b"P6\n1 1\n255\n\0\0\0"
        valid = success_response(ppm, 1, 1, 1)
        for broken in (
            b"bad",
            valid[:-1],
            valid + b"trailing",
            valid[:8] + struct.pack(">I", 2) + valid[12:],
            success_response(b"P6\n1 1\n255\n\0", 1, 1, 1),
        ):
            with self.subTest(size=len(broken)), self.assertRaises(ProtocolError):
                decode_responses(broken, 1)

    def test_structured_renderer_error_is_preserved(self) -> None:
        error = "font unavailable".encode()
        frame = struct.pack(">HHIIiII", 1, len(error), 0, 0, 0, 0, 0) + error
        value = decode_responses(b"MTRS0001" + struct.pack(">I", 1) + frame, 1)[0]
        self.assertEqual((value.status, value.error, value.ppm), (1, "font unavailable", b""))


if __name__ == "__main__":
    unittest.main()
