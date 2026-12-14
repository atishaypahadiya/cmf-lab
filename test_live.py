import io
import struct
import subprocess
import unittest

import live
import phone


class TouchMessage(unittest.TestCase):
    def test_matches_scrcpy_wire_format(self):
        self.assertEqual(
            live.touch_message(live.DOWN, 100, 200, (1080, 1920)),
            bytes.fromhex("02 00 0000000000000001 00000064 000000c8 0438 0780 ffff 00000000 00000000"))

    def test_release_has_no_pressure(self):
        message = live.touch_message(live.UP, 100, 200, (1080, 1920))
        self.assertEqual((message[1], message[22:24]), (1, b"\0\0"))


class VideoPackets(unittest.TestCase):
    def test_yields_sizes_and_frames_until_the_stream_ends(self):
        stream = io.BytesIO(
            struct.pack(">iii", -0x80000000, 1080, 2400)
            + struct.pack(">QI", 1 << 62, 3) + b"cfg"
            + struct.pack(">QI", 12345, 5) + b"frame")
        self.assertEqual(list(live.packets(stream)), [(1080, 2400), b"cfg", b"frame"])


class OpenShell(unittest.TestCase):
    """Runs the persistent shell against a local sh in place of the phone's."""

    def setUp(self):
        self.link = live.LiveLink("fake")
        self.link._shell = subprocess.Popen(["sh"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.link._shell.stdout.close)
        self.addCleanup(self.link._shell.communicate)

    def test_keeps_working_after_a_command_exits_or_reads_input(self):
        with self.assertRaisesRegex(phone.PhoneError, "went wrong"):
            self.link.shell("echo went wrong >&2; exit 3")
        self.assertEqual(self.link.shell("cat"), "")
        self.assertEqual(self.link.shell("printf 'no newline'"), "no newline")
        self.assertEqual(self.link.shell("echo fine"), "fine\n")


if __name__ == "__main__":
    unittest.main()
