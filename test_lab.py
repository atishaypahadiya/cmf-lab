import tempfile
import unittest
from pathlib import Path

import lab

ONE = "adb-1-a._adb-tls-connect._tcp  device product:x model:Pixel_8 device:y transport_id:4\n"
TWO = "R5CT  device usb:1 product:x model:SM_S911B device:y transport_id:5\n"
HEAD = "List of devices attached\n"


class Attached(unittest.TestCase):
    def test_the_only_phone_needs_no_configuration(self):
        self.assertEqual(lab.attached(HEAD + ONE, None), ("adb-1-a._adb-tls-connect._tcp", "4"))

    def test_never_guesses_between_two_phones(self):
        self.assertIsNone(lab.attached(HEAD + ONE + TWO, None))
        self.assertEqual(lab.attached(HEAD + ONE + TWO, "SM_S911B"), ("R5CT", "5"))

    def test_one_phone_listed_twice_is_one_phone(self):
        again = ONE.replace("adb-1-a", "adb-1-a (2)").replace("id:4", "id:6")
        self.assertEqual(lab.attached(HEAD + ONE + again, None)[1], "4")

    def test_ignores_phones_that_are_not_ready(self):
        self.assertIsNone(lab.attached(HEAD + ONE.replace(" device ", " offline "), None))
        self.assertIsNone(lab.attached(HEAD, None))


class Settings(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            if text is not None:
                path.write_text(text)
            return lab.load(path)

    def test_works_without_a_file(self):
        self.assertEqual(self.read(None), lab.Settings())

    def test_reads_the_phone(self):
        found = self.read('[phone]\nmodel = "A015"\nscreen_inches = 6.67\nbody_mm = [77, 164]\n')
        self.assertEqual(found, lab.Settings("A015", 6.67, (77, 164)))

    def test_a_misspelt_setting_is_not_silently_ignored(self):
        with self.assertRaisesRegex(SystemExit, "screen_inch"):
            self.read("[phone]\nscreen_inch = 6\n")

    def test_the_example_is_valid(self):
        self.assertEqual(lab.load(Path(lab.__file__).with_name("config.example.toml")).model, "A015")


if __name__ == "__main__":
    unittest.main()
