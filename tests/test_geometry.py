import struct
import unittest
import zlib

from glidepilot.geometry import (
    ScreenRegion,
    fit_patches,
    fit_within,
    snap_to_patch,
)
from glidepilot.platform.base import Frame, encode_png, resize_nearest


class RegionTest(unittest.TestCase):
    def test_corners_map_to_first_and_last_pixel(self):
        region = ScreenRegion(0, 0, 1920, 1080)
        self.assertEqual(region.to_input(0, 0), (0, 0))
        self.assertEqual(region.to_input(1000, 1000), (1919, 1079))

    def test_every_result_is_inside_the_region(self):
        for region in (ScreenRegion(-2560, 200, 2560, 1440), ScreenRegion(7, 9, 1, 1)):
            for x in range(0, 1001, 50):
                px, py = region.to_input(x, 1000 - x)
                self.assertTrue(region.left <= px < region.left + region.width)
                self.assertTrue(region.top <= py < region.top + region.height)

    def test_monitor_left_of_primary_has_negative_coordinates(self):
        self.assertEqual(ScreenRegion(-1920, 0, 1920, 1080).to_input(0, 0), (-1920, 0))

    def test_windows_dpi_scaling(self):
        # A 4K monitor at 150%: DPI awareness makes screenshot and cursor both physical.
        # The same target must land on the same fraction of the screen at any scale.
        for width, height in ((3840, 2160), (2560, 1440), (1920, 1080)):
            x, y = ScreenRegion(0, 0, width, height).to_input(250, 750)
            self.assertAlmostEqual(x / width, 0.25, delta=1.5 / width)
            self.assertAlmostEqual(y / height, 0.75, delta=1.5 / height)

    def test_retina_points_are_independent_of_screenshot_pixels(self):
        # 2880x1800 pixels captured, cursor space is 1440x900 points.
        frame = Frame(2880, 1800, bytes(2880 * 1800 * 3), ScreenRegion(0, 0, 1440, 900))
        self.assertEqual(frame.region.to_input(1000, 1000), (1439, 899))

    def test_round_trip_is_accurate_to_one_unit(self):
        region = ScreenRegion(100, 50, 2560, 1440)
        for point in ((100, 50), (1111, 777), (2659, 1489)):
            self.assertEqual(region.to_input(*region.to_normalized(*point)), point)

    def test_rejects_bad_values(self):
        region = ScreenRegion(0, 0, 100, 100)
        for x in (-1, 1001, float("nan")):
            with self.assertRaises(ValueError):
                region.to_input(x, 5)
        with self.assertRaises(ValueError):
            ScreenRegion(0, 0, 0, 10)


class SizeTest(unittest.TestCase):
    def test_fit_within(self):
        self.assertEqual(fit_within(3840, 2160, 1280), (1280, 720))
        self.assertEqual(fit_within(1080, 1920, 1280), (720, 1280))
        self.assertEqual(fit_within(800, 600, 1280), (800, 600))
        self.assertEqual(fit_within(10000, 1, 100), (100, 1))

    def test_fit_patches_matches_documented_sizes(self):
        # Sizes given in Anthropic's documentation for the standard tier.
        self.assertEqual(fit_patches(1920, 1080, 1568, 1568), (1456, 819))
        self.assertEqual(fit_patches(1075, 1520, 1568, 1568), (924, 1307))
        self.assertEqual(fit_patches(1000, 700, 1568, 1568), (1000, 700))

    def test_snap_to_patch(self):
        self.assertEqual(snap_to_patch(1280, 720), (1288, 728))
        self.assertEqual(snap_to_patch(3, 3), (28, 28))


class FrameTest(unittest.TestCase):
    def test_buffer_size_is_checked(self):
        with self.assertRaises(ValueError):
            Frame(2, 2, b"123", ScreenRegion(0, 0, 2, 2))

    def test_resize_nearest(self):
        rgb = b"\x01\x01\x01\x02\x02\x02\x03\x03\x03\x04\x04\x04"
        self.assertEqual(resize_nearest(rgb, 2, 2, 1, 1), b"\x01\x01\x01")
        self.assertEqual(len(resize_nearest(rgb, 2, 2, 5, 3)), 45)

    def test_png_is_well_formed(self):
        rgb = bytes(range(18))
        png = encode_png(rgb, 3, 2)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", png[16:24]), (3, 2))
        start = png.index(b"IDAT") + 4
        length = struct.unpack(">I", png[start - 8 : start - 4])[0]
        raw = zlib.decompress(png[start : start + length])
        self.assertEqual(raw, b"\0" + rgb[:9] + b"\0" + rgb[9:])

    def test_encode_reports_the_real_size(self):
        frame = Frame(4, 4, bytes(48), ScreenRegion(0, 0, 4, 4))
        image = frame.encode((2, 2))
        self.assertEqual((image.width, image.height), (2, 2))
        self.assertIn(image.mime, ("image/jpeg", "image/png"))

    def test_patch_is_clipped_at_the_edges(self):
        frame = Frame(100, 100, bytes(30000), ScreenRegion(0, 0, 100, 100))
        self.assertEqual(len(frame.patch(0, 0, 10)), 10 * 10 * 3)
        self.assertEqual(len(frame.patch(500, 500, 10)), 20 * 20 * 3)
