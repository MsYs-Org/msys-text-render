from __future__ import annotations

import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from msys_text_render import BatchRenderer, TextRenderError, TextRequest


def response_for(requests: int) -> bytes:
    frames = []
    for _index in range(requests):
        ppm = b"P6\n1 1\n255\n" + bytes((12, 34, 56))
        frames.append(struct.pack(">HHIIiII", 0, 0, 1, 1, 1, len(ppm), 0) + ppm)
    return b"MTRS0001" + struct.pack(">I", requests) + b"".join(frames)


class FakeRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def __call__(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((argv, kwargs))
        count = struct.unpack_from(">I", kwargs["input"], 8)[0]  # type: ignore[arg-type]
        stderr = (
            f"msys-text-render: requests={count} fonts=2 elapsed_ms=7.5 "
            "rss_kib=8000 pss_kib=5000 private_kib=4000 peak_rss_kib=9000\n"
        ).encode()
        return subprocess.CompletedProcess(argv, 0, response_for(count), stderr)


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.helper = Path(self.temporary.name) / "helper;not-a-shell"
        self.helper.write_bytes(b"placeholder")
        self.helper.chmod(0o700)
        self.runner = FakeRunner()
        self.renderer = BatchRenderer(
            self.helper, ":24", runner=self.runner, timeout=3
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_batch_is_one_argv_call_and_text_never_enters_shell(self) -> None:
        hostile = "$(touch /tmp/msys-text-render-injected); `id`; \u8bbe\u7f6e"
        requests = (
            TextRequest(hostile, 14),
            TextRequest("Bold", 20, weight="bold", foreground="#ABCDEF"),
        )
        results = self.renderer.render(requests)
        self.assertEqual(len(results), 2)
        self.assertEqual(len(self.runner.calls), 1)
        argv, kwargs = self.runner.calls[0]
        self.assertEqual(argv, [str(self.helper.resolve())])
        self.assertNotIn("shell", kwargs)
        self.assertNotIn(hostile, argv)
        self.assertIn(hostile.encode(), kwargs["input"])  # type: ignore[operator]
        self.assertEqual(kwargs["env"], {"DISPLAY": ":24"})
        self.assertEqual(self.renderer.last_metrics.pss_kib, 5000)  # type: ignore[union-attr]

    def test_raw_and_photo_cache_avoid_second_helper_call(self) -> None:
        request = TextRequest("\u4e2d\u6587", 16)
        first = self.renderer.render([request])[0]
        second = self.renderer.render([request])[0]
        self.assertIs(first, second)
        self.assertEqual(len(self.runner.calls), 1)

        created: list[dict[str, object]] = []

        class Root:
            tk = object()

        def factory(**kwargs: object) -> object:
            created.append(kwargs)
            return object()

        one = self.renderer.photo_images(Root(), [request], photo_factory=factory)[0]
        two = self.renderer.photo_images(Root(), [request], photo_factory=factory)[0]
        self.assertIs(one, two)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["format"], "PPM")

    def test_invalid_local_request_never_starts_helper(self) -> None:
        with self.assertRaisesRegex(ValueError, "weight"):
            self.renderer.render([TextRequest("bad", 14, weight="semibold")])
        with self.assertRaisesRegex(ValueError, "single printable line"):
            self.renderer.render([TextRequest("two\nlines", 14)])
        self.assertEqual(self.runner.calls, [])

    def test_helper_failure_is_bounded_and_structured(self) -> None:
        def failed(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            return subprocess.CompletedProcess(argv, 2, b"", b"invalid request")

        renderer = BatchRenderer(self.helper, ":24", runner=failed)
        with self.assertRaisesRegex(TextRenderError, "rc=2"):
            renderer.render([TextRequest("text", 14)])

    def test_display_and_helper_are_validated(self) -> None:
        with self.assertRaisesRegex(TextRenderError, "DISPLAY"):
            BatchRenderer(self.helper, "localhost:0", runner=self.runner)
        with self.assertRaises(TextRenderError):
            BatchRenderer(Path(self.temporary.name) / "missing", ":24")


if __name__ == "__main__":
    unittest.main()
