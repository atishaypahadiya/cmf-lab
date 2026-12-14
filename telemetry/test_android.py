import subprocess
import tempfile
import unittest
from pathlib import Path

ANDROID = Path(__file__).resolve().parent / "android"


class Reconnect(unittest.TestCase):
    def test_rules(self):
        with tempfile.TemporaryDirectory() as out:
            for command in (["javac", "-d", out, str(ANDROID / "src/com/cmflab/telemetry/Reconnect.java"),
                             str(ANDROID / "test/ReconnectTest.java")],
                            ["java", "-cp", out, "ReconnectTest"]):
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)


class FakePhone:
    def __init__(self):
        self.ran = []

    def shell(self, command):
        self.ran.append(command)
        return ""


class Setup(unittest.TestCase):
    def test_grants_only_what_auto_adb_needs(self):
        from android.build import allow_auto_adb
        phone = FakePhone()
        allow_auto_adb(phone)
        self.assertEqual(phone.ran, ["pm grant com.cmflab.telemetry android.permission.WRITE_SECURE_SETTINGS",
                                     "cmd deviceidle whitelist +com.cmflab.telemetry"])


if __name__ == "__main__":
    unittest.main()
