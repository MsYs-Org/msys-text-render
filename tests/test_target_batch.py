from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import unittest

from msys_text_render import BatchRenderer, TextRequest


def memory() -> dict[str, int]:
    values = {name: 0 for name in ("Pss", "Private_Clean", "Private_Dirty")}
    for line in Path("/proc/self/smaps_rollup").read_text(encoding="ascii").splitlines():
        name, separator, rest = line.partition(":")
        if separator and name in values:
            values[name] = int(rest.split()[0])
    values["Private"] = values["Private_Clean"] + values["Private_Dirty"]
    return values


@unittest.skipUnless(
    os.environ.get("DISPLAY") and os.environ.get("MSYS_TEXT_RENDER_HELPER"),
    "requires DISPLAY and MSYS_TEXT_RENDER_HELPER",
)
class TargetBatchTests(unittest.TestCase):
    def test_twenty_one_segments_use_one_short_lived_batch(self) -> None:
        renderer = BatchRenderer(
            os.environ["MSYS_TEXT_RENDER_HELPER"], os.environ["DISPLAY"]
        )
        sizes = (10, 11, 14, 16, 20)
        requests = tuple(
            TextRequest(
                f"{index:02d} Material MSYS \u8bbe\u7f6e\u5e94\u7528\u4e2d\u6587",
                sizes[index % len(sizes)],
                weight="bold" if index % 3 == 0 else "regular",
                foreground="#111827" if index % 2 else "#2563EB",
                background="#FFFFFF" if index % 2 else "#F7F7FA",
            )
            for index in range(21)
        )
        before = memory()
        started = time.monotonic()
        results = renderer.render(requests)
        elapsed = (time.monotonic() - started) * 1000
        after = memory()
        self.assertEqual(len(results), 21)
        self.assertTrue(all(result.ppm.startswith(b"P6\n") for result in results))
        self.assertTrue(all(result.width > 0 and result.advance > 0 for result in results))
        self.assertIsNotNone(renderer.last_metrics)
        self.assertEqual(renderer.last_metrics.requests, 21)  # type: ignore[union-attr]
        print(json.dumps({
            "wall_ms": round(elapsed, 1),
            "helper": renderer.last_metrics.__dict__,  # type: ignore[union-attr]
            "parent_pss_delta_kib": after["Pss"] - before["Pss"],
            "parent_private_delta_kib": after["Private"] - before["Private"],
            "ppm_bytes": sum(len(result.ppm) for result in results),
        }, sort_keys=True))

    def test_c_helper_rejects_malformed_frames_utf8_sizes_and_colors(self) -> None:
        helper = os.environ["MSYS_TEXT_RENDER_HELPER"]
        display = os.environ["DISPLAY"]

        def frame(
            text: bytes = b"valid",
            *,
            pixels: int = 14,
            foreground: int = 0x112233,
            flags: int = 0,
        ) -> bytes:
            fixed = struct.pack(
                ">HBBIII", pixels, 0, flags, foreground, 0xFFFFFF, len(text)
            )
            return b"MTRQ0001" + struct.pack(">I", 1) + fixed + text

        invalid = (
            b"bad",
            b"MTRQ0001" + struct.pack(">I", 257),
            frame(b"\xF0\x28\x8C\x28"),
            frame(pixels=5),
            frame(foreground=0xFF112233),
            frame(flags=1),
            frame() + b"trailing",
        )
        for payload in invalid:
            with self.subTest(size=len(payload)):
                completed = subprocess.run(
                    [helper],
                    input=payload,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env={"DISPLAY": display},
                    timeout=5,
                    check=False,
                )
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(completed.stdout, b"")

    def test_real_colors_utf8_and_hostile_text_never_reach_a_shell(self) -> None:
        helper = os.environ["MSYS_TEXT_RENDER_HELPER"]
        display = os.environ["DISPLAY"]
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / "shell-injection-marker"
            request = TextRequest(
                f"$(touch {marker}) ; `id` ; \u8bbe\u7f6e",
                18,
                weight="bold",
                foreground="#FF0000",
                background="#00FF00",
            )
            result = BatchRenderer(helper, display).render([request])[0]
            self.assertFalse(marker.exists())
            header_end = result.ppm.find(b"\n255\n") + len(b"\n255\n")
            pixels = result.ppm[header_end:]
            self.assertEqual(pixels[:3], bytes((0, 255, 0)))
            colors = {pixels[index : index + 3] for index in range(0, len(pixels), 3)}
            self.assertIn(bytes((255, 0, 0)), colors)
            self.assertGreater(len(colors), 2, "antialiasing should create blended colors")


if __name__ == "__main__":
    unittest.main()
