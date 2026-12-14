import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

import macropad


class Pad(unittest.TestCase):
    def setUp(self):
        self.pressed = []
        actions = {
            "mute": ("Toggle mute", lambda: self.pressed.append("mute")),
            "broken": ("Broken <b>", self.fail_to_run),
        }
        self.server = macropad.make_server(0, "secret", actions)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    @staticmethod
    def fail_to_run():
        raise OSError("no such app")

    def ask(self, method, path, token="secret"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        with contextlib.redirect_stderr(io.StringIO()):
            connection.request(method, path, headers={"X-Pad-Token": token} if token else {})
            reply = connection.getresponse()
            return reply.status, reply.read().decode()

    def test_only_this_mac_can_connect(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_page_has_a_button_per_action_and_no_token(self):
        status, page = self.ask("GET", "/", token=None)
        self.assertEqual(status, 200)
        self.assertIn('data-action="mute">Toggle mute<', page)
        self.assertIn("Broken &lt;b&gt;", page)
        self.assertNotIn("secret", page)

    def test_press_runs_the_action(self):
        self.assertEqual(self.ask("POST", "/press/mute")[0], 204)
        self.assertEqual(self.pressed, ["mute"])

    def test_press_needs_the_token(self):
        for token in (None, "wrong", "sécret"):
            with self.subTest(token):
                self.assertEqual(self.ask("POST", "/press/mute", token)[0], 403)
        self.assertEqual(self.pressed, [])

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


class Token(unittest.TestCase):
    def test_survives_a_restart_and_is_private(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "token"
            first = macropad.load_token(path)
            self.assertGreaterEqual(len(first), 20)
            self.assertEqual(macropad.load_token(path), first)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class Starters(unittest.TestCase):
    def test_the_six_starter_buttons(self):
        self.assertEqual(list(macropad.ACTIONS), ["mute", "play", "screenshot", "lock", "code", "terminal"])


if __name__ == "__main__":
    unittest.main()
