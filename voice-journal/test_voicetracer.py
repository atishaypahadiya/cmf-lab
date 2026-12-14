import re
import subprocess
import tempfile
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent / "app"


class Outbox(unittest.TestCase):
    def test_rules(self):
        with tempfile.TemporaryDirectory() as out:
            for command in (["javac", "-d", out, str(APP / "src/com/cmflab/voicetracer/Inbox.java"),
                             str(APP / "test/InboxTest.java")],
                            ["java", "-cp", out, "InboxTest"]):
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)


class Manifest(unittest.TestCase):
    def test_cannot_reach_the_internet(self):
        asked = re.findall(r'uses-permission android:name="android.permission.(\w+)"',
                           (APP / "AndroidManifest.xml").read_text())
        self.assertIn("RECORD_AUDIO", asked)
        self.assertNotIn("INTERNET", asked)


if __name__ == "__main__":
    unittest.main()
