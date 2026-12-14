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


class Addresses(unittest.TestCase):
    def test_a_server_knows_its_own(self):
        for name in ("localhost:8787", "127.0.0.1:8787", lab.fresh_address(8787)):
            self.assertTrue(lab.own_address(name, 8787), name)

    def test_and_nobody_elses(self):
        for name in ("localhost", "localhost:87870", "localhost:8788", "evil.example:8787", "localhost.evil.example:8787",
                     "evil-localhost:8787", "192.168.1.5:8787", "", lab.fresh_address(8788)):
            self.assertFalse(lab.own_address(name, 8787), name)


class Proof(unittest.TestCase):
    def test_only_the_secret_proves_it(self):
        made = lab.proof("s3cret", "a challenge")
        self.assertTrue(lab.proves("s3cret", "a challenge", made))
        for given in ("", "s3cret", "pässword", "\udcff", lab.proof("guess", "a challenge"), lab.proof("s3cret", "another")):
            self.assertFalse(lab.proves("s3cret", "a challenge", given))

    def test_every_page_gets_the_script_for_it(self):
        for name in ("macropad.html", "sonar.html", "telemetry/phone.html"):
            self.assertIn("async function prove(", lab.page(lab.FILE.parent / name), name)

    def test_it_does_not_contain_the_secret(self):
        self.assertNotIn("s3cret", lab.proof("s3cret", "a challenge"))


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
