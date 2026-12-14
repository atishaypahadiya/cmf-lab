import re
import unittest
from pathlib import Path

import cv2

APP = Path(__file__).resolve().parent / "app"
BOARD = (APP / "src/com/cmflab/magscan/Board.java").read_text()
SCREENS = (1080, 2400), (1440, 3120), (720, 1600), (1080, 1920)


def number(name):
    return int(re.search(rf"\b{name} = (\d+)", BOARD)[1])


class Printed(unittest.TestCase):
    def test_the_tags_are_the_ones_opencv_looks_for(self):
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_25h9)
        wanted = ["".join("1" if cell else "0" for cell in row)
                  for name in (0, 1) for row in cv2.aruco.generateImageMarker(dictionary, name, 7)]
        self.assertEqual(re.findall(r'"([01]{7})"', BOARD), wanted)

    def test_fills_the_width_and_keeps_a_light_margin_all_round(self):
        across, down, apart, light = (number(name) for name in ("ACROSS", "DOWN", "APART", "LIGHT"))
        for width, height in SCREENS:
            with self.subTest(screen=(width, height)):
                cell = min(width // across, height // down)
                self.assertGreaterEqual(width, 9 * cell)
                self.assertGreaterEqual(apart, 9)
                self.assertGreaterEqual(light - apart - 7, 2)
                self.assertGreater((apart + 7) * cell / height, 0.7)
                # A camera hole near the top would be a black bite out of the margin.
                self.assertGreaterEqual((height - light * cell) / 2 / height, 0.045)

    def test_light_parts_are_soft_so_that_they_do_not_bloom(self):
        self.assertIn("0xFFB8B8B8", BOARD)
        self.assertNotIn("Color.WHITE", BOARD)


class Manifest(unittest.TestCase):
    def test_asks_for_no_permissions(self):
        self.assertNotIn("uses-permission", (APP / "AndroidManifest.xml").read_text())


if __name__ == "__main__":
    unittest.main()
