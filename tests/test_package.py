from __future__ import annotations

import json
from pathlib import Path
import struct
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PackageTests(unittest.TestCase):
    def test_manifest_and_runtime_files(self) -> None:
        manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["package"]["id"], "org.msys.text-render")
        self.assertEqual(manifest["package"]["version"], "0.1.0")
        self.assertEqual(manifest["components"][0]["lifecycle"], "manual")
        self.assertEqual(manifest["components"][0]["restart"], "never")
        for relative in (
            "files/bin/msys-xft-render-batch",
            "files/lib/msys_text_render/client.py",
            "files/lib/msys_text_render/protocol.py",
            "src/msys_xft_render_batch.c",
            "scripts/build_target.sh",
        ):
            with self.subTest(path=relative):
                self.assertTrue((ROOT / relative).is_file())

    def test_helper_is_aarch64_and_protocol_source_is_bounded(self) -> None:
        data = (ROOT / "files/bin/msys-xft-render-batch").read_bytes()
        self.assertEqual(data[:4], b"\x7fELF")
        self.assertEqual(struct.unpack_from("<H", data, 18)[0], 183)
        source = (ROOT / "src/msys_xft_render_batch.c").read_text(encoding="utf-8")
        self.assertIn('#define MAX_REQUESTS 256U', source)
        self.assertIn('#define MAX_BATCH_PPM_BYTES', source)
        self.assertIn("utf8_is_single_line", source)
        self.assertNotIn("system(", source)
        self.assertNotIn("popen(", source)


if __name__ == "__main__":
    unittest.main()
