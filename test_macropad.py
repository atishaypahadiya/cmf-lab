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
        self.server = macropad.make_server(0, "pad-token", actions)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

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
        self.assertEqual(self.ask("POST", "/press/broken")[0], 500)
        self.assertEqual(self.ask("POST", "/press/mute")[0], 204)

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


class Permissions(unittest.TestCase):
    def test_asks_and_fails_instead_of_silently_doing_nothing(self):
        asked, ran = [], []
        action = macropad.needs(lambda: False, lambda: asked.append(1), lambda: ran.append(1))
        with self.assertRaisesRegex(PermissionError, "System Settings"):
            action()
        self.assertEqual((asked, ran), ([1], []))

    def test_runs_once_allowed(self):
        ran = []
        macropad.needs(lambda: True, self.fail, lambda: ran.append(1))()
        self.assertEqual(ran, [1])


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
