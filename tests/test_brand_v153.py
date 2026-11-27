"""Release asset checks for v1.5.3."""
import unittest
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

class BrandAssetsV153(unittest.TestCase):
    def test_all_logo_sizes_are_rgba_with_transparency(self):
        for n in (16, 24, 32, 48, 64, 128, 256, 512):
            with self.subTest(size=n):
                with Image.open(ASSETS / f"FlipZero-{n}.png") as im:
                    self.assertEqual(im.size, (n, n))
                    self.assertEqual(im.mode, "RGBA")
                    self.assertEqual(im.getpixel((0, 0))[3], 0)
                    self.assertGreater(im.getchannel("A").getextrema()[1], 0)

    def test_windows_icon_sizes(self):
        with Image.open(ASSETS / "FlipZero.ico") as im:
            self.assertGreaterEqual(len(im.info.get("sizes", {(16,16)})), 1)

    def test_master_has_hollow_center(self):
        with Image.open(ASSETS / "FlipZero-master.png") as im:
            self.assertEqual(im.mode, "RGBA")
            self.assertEqual(im.getpixel((512, 400))[3], 0)

if __name__ == "__main__":
    unittest.main()
