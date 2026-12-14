import contextlib
import http.client
import io
import json
import os
import re
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import lab
import macropad


class Pad(unittest.TestCase):
    def setUp(self):
        self.pressed = []
        actions = {
            "mute": ("Toggle mute", lambda: self.pressed.append("mute")),
            "broken": ("Broken <b>", self.fail_to_run),
        }
        self.reported = []
        self.server = macropad.make_server(0, "pad-token", actions, report=self.report)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def report(self, tool, action, error=None, **more):
        self.reported.append((tool, action, error, more))
        return "What to do about it"

    @staticmethod
    def fail_to_run():
        raise OSError("no such app")

    def challenge(self):
        return self.send("GET", "/challenge")[1]

    def ask(self, method, path, token="pad-token"):
        challenge = self.challenge()
        return self.send(method, path, challenge, token and lab.proof(token, f"{challenge} {method} {path}"))

    def send(self, method, path, challenge=None, proof=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        headers = {"X-Pad-Challenge": challenge, "X-Pad-Proof": proof} if proof else {}
        with contextlib.redirect_stderr(io.StringIO()):
            connection.request(method, path, headers=headers)
            reply = connection.getresponse()
            return reply.status, reply.read().decode()

    def test_only_this_mac_can_connect(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_page_has_a_button_per_action_and_no_token(self):
        status, page = self.ask("GET", "/", token=None)
        self.assertEqual(status, 200)
        self.assertIn('data-action="mute">Toggle mute<', page)
        self.assertIn("Broken &lt;b&gt;", page)
        self.assertNotIn("pad-token", page)

    def test_press_runs_the_action(self):
        self.assertEqual(self.ask("POST", "/press/mute")[0], 204)
        self.assertEqual(self.pressed, ["mute"])

    def test_press_needs_the_token(self):
        for token in (None, "wrong", "sécret"):
            with self.subTest(token):
                self.assertEqual(self.ask("POST", "/press/mute", token)[0], 403)
        self.assertEqual(self.pressed, [])

    def test_the_token_itself_is_not_a_proof(self):
        self.assertEqual(self.send("POST", "/press/mute", self.challenge(), "pad-token")[0], 403)
        self.assertEqual(self.pressed, [])

    def test_an_overheard_press_cannot_be_used_again_or_for_another_button(self):
        challenge = self.challenge()
        proof = lab.proof("pad-token", f"{challenge} POST /press/mute")
        self.assertEqual(self.send("POST", "/press/mute", challenge, proof)[0], 204)
        self.assertEqual(self.send("POST", "/press/mute", challenge, proof)[0], 403)
        challenge = self.challenge()
        proof = lab.proof("pad-token", f"{challenge} GET /status")
        self.assertEqual(self.send("POST", "/press/mute", challenge, proof)[0], 403)
        self.assertEqual(self.pressed, ["mute"])

    def test_only_a_recent_challenge_from_this_server_counts(self):
        made_up = "0" * 32
        self.assertEqual(self.send("GET", "/status", made_up, lab.proof("pad-token", f"{made_up} GET /status"))[0], 403)
        with mock.patch.object(macropad, "CHALLENGE_SECONDS", 0):
            self.assertEqual(self.ask("GET", "/status")[0], 403)

    def test_a_link_cannot_press(self):
        self.assertEqual(self.ask("GET", "/press/mute")[0], 404)
        self.assertEqual(self.pressed, [])

    def test_unknown_action(self):
        self.assertEqual(self.ask("POST", "/press/format-disk")[0], 404)

    def test_failed_action_is_reported(self):
        self.assertEqual(self.ask("POST", "/press/broken"), (500, "What to do about it"))
        tool, action, error, more = self.reported[0]
        self.assertEqual((tool, action, str(error)), ("macropad", "broken", "no such app"))
        self.assertIn("pad-token", more["secrets"])
        self.assertIn("broken", " ".join(more["log"]))
        self.assertEqual(self.ask("POST", "/press/mute")[0], 204)

    def test_the_last_press_can_be_flagged_once(self):
        self.ask("POST", "/press/mute")
        self.assertEqual(self.ask("POST", "/flag"), (200, "What to do about it"))
        self.assertEqual((self.reported[0][1], self.reported[0][3]["flagged"]), ("mute", True))
        self.assertEqual(self.ask("POST", "/flag")[0], 410)

    def test_there_must_be_a_recent_press_that_seemed_to_work(self):
        self.assertEqual(self.ask("POST", "/flag")[0], 410)
        self.ask("POST", "/press/broken")
        self.assertEqual(self.ask("POST", "/flag")[0], 410)
        with mock.patch.object(macropad, "FLAG_SECONDS", -1):
            self.ask("POST", "/press/mute")
            self.assertEqual(self.ask("POST", "/flag")[0], 410)

    def test_flagging_needs_the_token(self):
        self.ask("POST", "/press/mute")
        self.assertEqual(self.ask("POST", "/flag", token="wrong")[0], 403)
        self.assertEqual(self.reported, [])

    def test_status(self):
        self.assertEqual(self.ask("GET", "/status", token=None)[0], 403)
        status, body = self.ask("GET", "/status")
        self.assertEqual(status, 200)
        values = json.loads(body)
        self.assertEqual(set(values), {"cpu", "ram", "battery"})
        self.assertTrue(0 <= values["ram"] <= 100)


class FakeStop:
    """Lets the connection loop run a set number of times."""

    def __init__(self, rounds):
        self.rounds = rounds

    def wait(self, _):
        self.rounds -= 1
        return self.rounds < 0


class Connecting(unittest.TestCase):
    def test_waits_for_the_phone_then_opens_the_pad_once(self):
        answers = iter([macropad.PhoneError("no phone"), "phone", macropad.PhoneError("dropped"), "phone"])
        opened = []

        def connect():
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with contextlib.redirect_stdout(io.StringIO()) as out:
            macropad.keep_connected(connect, opened.append, FakeStop(3))
        self.assertEqual(opened, ["phone"])
        self.assertIn("Waiting for the phone", out.getvalue())


class Action(unittest.TestCase):
    """Each action against a pretend Mac, which does as it is told only if `works`."""

    def setUp(self):
        self.works, self.ran = True, []
        self.enterContext(mock.patch.object(macropad, "SETTLE_SECONDS", 0))
        self.enterContext(mock.patch.object(macropad, "run", self.run_command))

    def run_command(self, *args, **_):
        self.ran.append(args)
        return self.answer(args)


class Mute(Action):
    muted = "false"

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(macropad, "MUTED_OUTPUT", Path("/nonexistent/muted_output")))

    def answer(self, args):
        script = args[-1]
        if script.startswith("set volume") and self.works:
            self.muted = script.rsplit(" ", 1)[1]
        return self.muted if script.startswith("output muted") else ""

    def test_flips_both_ways(self):
        self.assertEqual(macropad.toggle_mute(), {"before": {"muted": False}, "after": {"muted": True}})
        self.assertEqual(macropad.toggle_mute(), {"before": {"muted": True}, "after": {"muted": False}})

    def test_fails_if_it_did_not_flip(self):
        self.works = False
        with self.assertRaises(macropad.Failed) as caught:
            macropad.toggle_mute()
        self.assertEqual(caught.exception.evidence["after"], {"muted": False})


class FakeSound:
    """A Mac with a monitor that has no mute control. Keeps every change in order."""

    Device = macropad.sound.Device
    speakers_device, monitor = Device(1, "speakers", "MacBook Speakers"), Device(2, "monitor", "Some Monitor")

    def __init__(self):
        self.connected, self.now = [self.speakers_device, self.monitor], self.monitor
        self.silent, self.changes, self.stuck = {self.speakers_device: False}, [], set()

    def output(self):
        return self.now

    def speakers(self):
        return next((device for device in self.connected if device == self.speakers_device), None)

    def find(self, uid):
        return next((device for device in self.connected if device.uid == uid), None)

    def muted(self, device):
        return self.silent.get(device)

    def use(self, device):
        self.changes.append(f"use {device.uid}")
        if "use" not in self.stuck:
            self.now = device

    def mute(self, device, on):
        self.changes.append(f"mute {device.uid} {on}")
        if "mute" not in self.stuck:
            self.silent[device] = on


class MuteOnAMonitor(Action):
    def setUp(self):
        super().setUp()
        self.mac = FakeSound()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.note = Path(folder.name) / "muted_output"
        self.enterContext(mock.patch.object(macropad, "sound", self.mac))
        self.enterContext(mock.patch.object(macropad, "MUTED_OUTPUT", self.note))

    def answer(self, args):
        muted = self.mac.muted(self.mac.now)
        if args[-1].startswith("set volume"):
            self.mac.mute(self.mac.now, args[-1].endswith("true"))
        return "missing value" if muted is None else str(muted).lower()

    def test_moves_to_muted_speakers_and_back(self):
        seen = macropad.toggle_mute()
        self.assertEqual(seen["before"], {"output": "Some Monitor", "muted": None})
        self.assertEqual(seen["after"], {"output": "MacBook Speakers", "muted": True})
        self.assertEqual(macropad.toggle_mute()["after"], {"output": "Some Monitor", "muted": None})
        self.assertEqual((self.mac.silent[self.mac.speakers_device], self.note.exists()), (False, False))

    def test_the_speakers_are_never_heard(self):
        macropad.toggle_mute(), macropad.toggle_mute()
        self.assertEqual(self.mac.changes, ["mute speakers True", "use speakers", "use monitor", "mute speakers False"])

    def test_stays_on_the_monitor_if_the_speakers_will_not_mute(self):
        self.mac.stuck.add("mute")
        with self.assertRaises(macropad.Failed):
            macropad.toggle_mute()
        self.assertEqual((self.mac.now, self.note.exists()), (self.mac.monitor, False))

    def test_puts_the_speakers_back_if_the_sound_will_not_move(self):
        self.mac.stuck.add("use")
        with self.assertRaises(macropad.Failed):
            macropad.toggle_mute()
        self.assertEqual((self.mac.silent[self.mac.speakers_device], self.note.exists()), (False, False))

    def test_speakers_you_had_muted_stay_muted(self):
        self.mac.silent[self.mac.speakers_device] = True
        macropad.toggle_mute(), macropad.toggle_mute()
        self.assertTrue(self.mac.silent[self.mac.speakers_device])

    def test_a_monitor_unplugged_meanwhile(self):
        macropad.toggle_mute()
        self.mac.connected.remove(self.mac.monitor)
        self.assertEqual(macropad.toggle_mute()["after"], {"output": "MacBook Speakers", "muted": False})
        self.assertFalse(self.note.exists())

    def test_if_you_changed_the_sound_yourself_the_monitor_is_forgotten(self):
        macropad.toggle_mute()
        self.mac.silent[self.mac.speakers_device] = False
        self.assertEqual(macropad.toggle_mute(), {"before": {"muted": False}, "after": {"muted": True}})
        macropad.toggle_mute()
        self.assertEqual((self.mac.now, self.note.exists()), (self.mac.speakers_device, False))

    def test_without_speakers_the_monitor_is_named(self):
        self.mac.connected.remove(self.mac.speakers_device)
        with self.assertRaisesRegex(macropad.Unavailable, "Some Monitor"):
            macropad.toggle_mute()


class Play(Action):
    app, playing = "com.google.Chrome", True

    def answer(self, args):
        if args[-1] == "toggle" and self.works:
            self.playing = not self.playing
        return json.dumps({"app": self.app, "playing": self.playing})

    def test_flips(self):
        seen = macropad.play_pause()
        self.assertEqual((seen["before"]["playing"], seen["after"]["playing"]), (True, False))

    def test_fails_if_the_app_ignored_it(self):
        self.works = False
        with self.assertRaisesRegex(macropad.Failed, "com.google.Chrome"):
            macropad.play_pause()

    def test_nothing_to_play(self):
        self.app = None
        with self.assertRaises(macropad.Unavailable):
            macropad.play_pause()
        self.assertEqual(len(self.ran), 1)


class Screenshot(Action):
    def setUp(self):
        super().setUp()
        self.clipboard, self.allowed = {"changes": 7, "image": True}, True
        self.enterContext(mock.patch.object(macropad, "clipboard", lambda: dict(self.clipboard)))
        self.enterContext(mock.patch.object(macropad, "may_record_screen", lambda: self.allowed))

    def answer(self, args):
        if not self.allowed:
            raise macropad.Failed("screencapture failed", exit_code=1)
        if self.works:
            self.clipboard = {"changes": 8, "image": True}
        return ""

    def test_lands_on_the_clipboard(self):
        self.assertEqual(macropad.screenshot()["after"]["changes"], 8)

    def test_fails_if_the_clipboard_is_as_it_was(self):
        self.works = False
        with self.assertRaisesRegex(macropad.Failed, "clipboard"):
            macropad.screenshot()

    def test_fails_if_something_else_was_copied(self):
        self.works, changes = False, iter([7, 8])
        with mock.patch.object(macropad, "clipboard", lambda: {"changes": next(changes, 8), "image": False}), \
                self.assertRaises(macropad.Failed):
            macropad.screenshot()

    def test_names_the_missing_permission(self):
        self.allowed = False
        with self.assertRaisesRegex(macropad.MissingPermission, "Screen"):
            macropad.screenshot()

    def test_never_keeps_what_was_on_the_clipboard(self):
        self.assertEqual(set(macropad.screenshot()["before"]), {"changes", "image"})


class Opening_apps_and_locking(Action):
    front_app, is_locked = "com.google.Chrome", False

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(macropad, "front", lambda: self.front_app))
        self.enterContext(mock.patch.object(macropad, "locked", lambda: self.is_locked))

    def answer(self, args):
        if self.works:
            self.front_app = "com.apple.Terminal"
        return ""

    def test_the_app_comes_to_the_front(self):
        self.assertEqual(macropad.opener("com.apple.Terminal")()["after"], {"front": "com.apple.Terminal"})

    def test_fails_if_it_does_not(self):
        self.works = False
        with self.assertRaises(macropad.Failed):
            macropad.opener("com.apple.Terminal")()

    def test_a_locked_mac_cannot_show_it(self):
        self.works, self.is_locked = False, True
        with self.assertRaises(macropad.Unavailable):
            macropad.opener("com.apple.Terminal")()

    def test_lock(self):
        with mock.patch.object(macropad, "lock_screen", lambda: setattr(self, "is_locked", True)):
            self.assertEqual(macropad.lock()["after"], {"locked": True})

    def test_lock_that_does_nothing(self):
        with mock.patch.object(macropad, "lock_screen", lambda: None), self.assertRaises(macropad.Failed):
            macropad.lock()


class Secret(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "token"

    def start(self, port=0):
        server, secret = macropad.start_server(port, self.file)
        self.addCleanup(server.server_close)
        return server, secret

    def test_each_start_has_its_own_and_keeps_it_private(self):
        self.file.write_text("from last time")
        self.file.chmod(0o644)
        (_, first), (_, second) = self.start(), self.start()
        self.assertGreaterEqual(len(first), 20)
        self.assertNotEqual(first, second)
        self.assertEqual(self.file.read_text(), second)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)

    def test_a_second_server_that_cannot_start_leaves_the_first_ones_alone(self):
        server, secret = self.start()
        with self.assertRaises(OSError):
            self.start(server.server_port)
        self.assertEqual(self.file.read_text(), secret)


class Opening(unittest.TestCase):
    def setUp(self):
        self.ran, self.reverse_works = [], True
        self.enterContext(mock.patch.dict(os.environ, {"PHONE_SERIAL": "fake"}))
        self.enterContext(mock.patch.object(macropad.Phone, "_run", staticmethod(self.adb)))

    def adb(self, *args):
        self.ran.append(" ".join(args))
        if "reverse" in args and not self.reverse_works:
            raise macropad.PhoneError("cannot bind listener: Address already in use")
        return b""

    def link(self):
        macropad.open_pad(macropad.Phone(), 8787, "s3cret")
        return re.search(r"http://\S+", self.ran[-1])[0].strip("'")

    def test_every_link_has_an_address_nobody_has_seen(self):
        first, second = self.link(), self.link()
        self.assertRegex(first, r"^http://[0-9a-f]{16}\.localhost:8787/#s3cret$")
        self.assertNotEqual(first, second)

    def test_shows_the_pad_that_is_being_served(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "token"
            server, secret = macropad.start_server(0, file)
            self.addCleanup(server.server_close)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            macropad.show(server.server_port, file)
        self.assertIn(" reverse ", self.ran[0])
        self.assertIn(f"#{secret}", self.ran[1])

    def test_says_so_when_nothing_is_served(self):
        with socket.create_server(("127.0.0.1", 0)) as taken:
            port = taken.getsockname()[1]
        with self.assertRaisesRegex(macropad.PhoneError, "not running"):
            macropad.show(port, Path("missing"))
        self.assertEqual(self.ran, [])

    def test_the_secret_stays_here_when_another_app_holds_the_port(self):
        self.reverse_works = False
        with self.assertRaisesRegex(macropad.PhoneError, "in use"):
            macropad.connect_phone(8787)
        self.assertNotIn("s3cret", " ".join(self.ran))


class Starters(unittest.TestCase):
    def test_the_six_starter_buttons(self):
        self.assertEqual(list(macropad.ACTIONS), ["mute", "play", "screenshot", "lock", "code", "terminal"])


if __name__ == "__main__":
    unittest.main()
