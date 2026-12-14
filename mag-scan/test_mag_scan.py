import asyncio
import contextlib
import json
import socket
import struct
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

import field
import mag_scan
import tracking
from tomograph import Scanner


class Recorder:
    def __init__(self):
        self.phone, self.turns, self.readings = None, [], []

    def connected(self, phone):
        self.phone = phone

    def turn(self, when, quaternion):
        self.turns.append((when, quaternion))

    def reading(self, when, raw):
        self.readings.append((when, raw))


class Stream(unittest.TestCase):
    def test_reads_the_phone_until_it_hangs_up(self):
        here, there = socket.socketpair()
        heard = []

        def phone():
            heard.append(there.recv(100))
            there.sendall(json.dumps({"chip": "qmc"}).encode() + b"\n")
            for n in range(3):
                now = 5_000_000_000 + n * 20_000_000
                there.sendall(struct.pack(">cqq6f", b"M", now, now + 2_000_000, 1, 2, 3, 4, 5, 6))
                there.sendall(struct.pack(">cqq6f", b"R", now, now + 2_000_000, 0, 0, 0, 1, 0, 0))
            there.close()
        thread = threading.Thread(target=phone)
        thread.start()
        scanner = Recorder()
        before = time.monotonic()
        with self.assertRaises(ConnectionError):
            mag_scan.follow(here, scanner, 20_000, 0.4)
        thread.join()
        self.assertEqual(heard, [b"20000\n0.40\n"])
        self.assertEqual(scanner.phone, {"chip": "qmc"})
        self.assertEqual([raw for _, raw in scanner.readings], [(1, 2, 3)] * 3)
        self.assertEqual([turn for _, turn in scanner.turns], [(0, 0, 0, 1)] * 3)
        self.assertAlmostEqual(scanner.readings[0][0], before, delta=0.2)

    def test_measures_the_tags_by_the_panel(self):
        phone = {"screen_px": [1080, 2400], "tag_px": 840, "apart_px": 1080, "dpi": 330.5}
        exact, reported = mag_scan.measured(phone, 6.67), mag_scan.measured(phone, None)
        self.assertAlmostEqual(exact["tag_mm"], 54.07, places=2)
        self.assertAlmostEqual(exact["apart_mm"], 69.52, places=2)
        # Without the maker's figure there is only the phone's word for it.
        self.assertAlmostEqual(reported["tag_mm"], 840 * 25.4 / 330.5)
        self.assertEqual(mag_scan.measured({"chip": "qmc"}, 6.67), {"chip": "qmc"})

    def test_an_app_that_is_not_open_hangs_up_at_once(self):
        here, there = socket.socketpair()
        there.close()
        with self.assertRaises(ConnectionError):
            mag_scan.follow(here, Recorder(), 20_000, 0.4)


class FakeAdb:
    """Like the real one, it makes the socket's file only for a link it does not already know."""

    def __init__(self):
        self.known, self.met = {}, 0

    def __call__(self, *args):
        if "--remove" in args:
            if (known := self.known.pop(args[-1], None)):
                known.close()
        elif "forward" in args and args[-2] not in self.known:
            server = self.known[args[-2]] = socket.socket(socket.AF_UNIX)
            server.bind(args[-2].partition(":")[2])
            server.listen()
            threading.Thread(target=self.serve, args=(server,), daemon=True).start()
        return ""

    def serve(self, server):
        with contextlib.suppress(OSError):
            while True:
                client, _ = server.accept()
                self.met += 1
                client.recv(100)
                client.sendall(b'{"chip": "qmc"}\n')
                client.close()


class Reconnecting(unittest.TestCase):
    def test_comes_back_after_a_drop_that_adb_did_not_notice(self):
        # A short folder, because a socket's path may only be about a hundred characters long.
        with tempfile.TemporaryDirectory(dir="/tmp") as folder:
            adb = FakeAdb()
            with mock.patch.object(mag_scan, "SOCKET", Path(folder) / "s"), mock.patch.object(mag_scan, "adb", adb):
                link = mag_scan.PhoneLink(types.SimpleNamespace(mains=60, connected=lambda phone: None))
                for _ in range(3):
                    with self.assertRaises(ConnectionError):
                        link._connect("phone")
                self.assertEqual(adb.met, 3)
                link.hang_up()
                self.assertEqual(adb.known, {})


class Screen(unittest.TestCase):
    def test_each_press_reaches_the_phone_and_lasts_through_a_reconnection(self):
        here, there = socket.socketpair()
        link = mag_scan.PhoneLink(None)
        link.nudge(0.05)
        self.assertEqual(link.screen, 0.45)
        link._link = here
        link.nudge(-0.1)
        self.assertEqual(there.recv(100), b"0.35\n")
        here.close()
        link.nudge(0.05)
        self.assertEqual(link.screen, 0.4)

    def test_stays_between_readable_and_full(self):
        link = mag_scan.PhoneLink(None)
        for _ in range(40):
            link.nudge(-0.05)
        self.assertEqual(link.screen, 0.05)
        for _ in range(40):
            link.nudge(0.05)
        self.assertEqual(link.screen, 1)


class Cameras(unittest.TestCase):
    def test_asks_for_the_picture_that_sees_the_most(self):
        camera = mock.Mock(read=lambda: (False, None))
        with mock.patch.object(mag_scan.cv2, "VideoCapture", return_value=camera):
            mag_scan.Camera(None, mag_scan.Preview())._watch(0, threading.Event())
        asked = dict(call.args for call in camera.set.call_args_list)
        self.assertEqual((asked[cv2.CAP_PROP_FRAME_HEIGHT], asked[cv2.CAP_PROP_FRAME_WIDTH]), tracking.PICTURE)

    def test_picks_the_macs_own_and_never_a_phones(self):
        both = [("2B", "Somebody’s iPhone Camera"), ("6C", "MacBook Pro Camera")]
        self.assertEqual(mag_scan.built_in(both), 1)
        self.assertEqual(mag_scan.built_in(both[::-1]), 1)
        self.assertIsNone(mag_scan.built_in(both[:1]))


class Preview(unittest.TestCase):
    def setUp(self):
        self.preview, self.frame = mag_scan.Preview(), np.zeros((1080, 1920), np.uint8)
        self.frame[:, :480] = 200

    def test_nothing_is_made_unless_someone_is_watching(self):
        self.preview.offer(self.frame, {}, None, 1.0)
        self.assertIsNone(self.preview.latest)

    def test_mirrors_the_picture_and_the_outline_together(self):
        self.preview.watching = 1
        self.preview.offer(self.frame, {1: np.float32([[0, 0], [480, 0], [480, 1080], [0, 1080]])}, 43.21, 1.0)
        about, jpeg = self.preview.latest
        shown = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_UNCHANGED)
        self.assertEqual(shown.shape, (270, 480))
        self.assertGreater(shown[:, -100:].mean(), 150)
        self.assertLess(shown[:, :300].mean(), 20)
        self.assertEqual(about, {"tags": [[[1, 0], [0.75, 0], [0.75, 1], [1, 1]]], "cm": 43})

    def test_keeps_the_shape_of_the_cameras_picture(self):
        self.preview.watching = 1
        self.preview.offer(np.zeros(tracking.PICTURE, np.uint8), {}, None, 1.0)
        shown = cv2.imdecode(np.frombuffer(self.preview.latest[1], np.uint8), cv2.IMREAD_UNCHANGED)
        self.assertEqual(shown.shape, (362, 480))

    def test_is_slower_than_the_camera(self):
        self.preview.watching = 1
        made = set()
        for n in range(30):
            self.preview.offer(self.frame, {}, None, 1 + n / 30)
            made.add(id(self.preview.latest[0]))
            self.keep = getattr(self, "keep", []) + [self.preview.latest]
        self.assertLessEqual(len(made), 16)


class Session:
    def __init__(self):
        self.running, self.trouble, self.screen = 0, "", 0.4

    def nudge(self, step):
        self.screen = round(self.screen + step, 2)

    def start(self):
        self.running += 1

    def stop(self):
        self.running -= 1


class Server(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.scanner = Scanner(Path(folder.name) / "calibration.json", tracking.board(54.07, 69.52))
        self.session = Session()
        self.preview = mag_scan.Preview()
        app = mag_scan.make_app(self.scanner, self.session, self.preview, Path(folder.name) / "scans", linger=0.1)
        self.client = TestClient(TestServer(app, host="127.0.0.1"))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_serves_the_page(self):
        answer = await self.client.get("/")
        self.assertEqual(answer.status, 200)
        self.assertIn("<canvas", await answer.text())

    async def test_sends_the_scan_so_far_then_only_changes(self):
        self.scanner.grid.add((1, 1, 1), (3, 4, 0))
        async with self.client.ws_connect("/live") as live:
            first = await live.receive_json()
            self.assertEqual(first["cells"], [[0, 0, 0, 1, 5.0, 3.0, 4.0, 0.0, None]])
            self.scanner.grid.add((11, 1, 1), (3, 4, 0))
            seen = {tuple(row[:3]): row for row in first["cells"]}
            for _ in range(5):
                seen.update({tuple(row[:3]): row for row in (await live.receive_json())["cells"]})
            self.assertEqual(sorted(seen.values()), self.scanner.grid.rows())
            self.assertEqual((await live.receive_json())["cells"], [])

    async def test_lines_of_the_field_follow_when_the_scan_changes(self):
        def magnet():
            for cell in np.ndindex(16, 5, 16):
                at = np.array(cell) * 5.0 + 1
                self.scanner.grid.add(at, field.dipole(at - (40, -20, 40), np.array([4e6, 0, 0])))

        async def next_picture(live):
            for _ in range(60):
                if "picture" in (message := await live.receive_json()):
                    return message["picture"]
            self.fail("no picture")
        async with self.client.ws_connect("/live") as live:
            self.assertIsNone((await live.receive_json())["picture"])
            magnet()
            found = await next_picture(live)
            self.assertGreater(len(found["lines"]), 3)
            for _ in range(20):
                self.assertNotIn("picture", await live.receive_json())
            async with self.client.ws_connect("/live") as late:
                self.assertEqual((await late.receive_json())["picture"], found)
            self.scanner.command("clear")
            self.assertIsNone(await next_picture(live))

    async def test_brackets_change_the_phones_brightness(self):
        async with self.client.ws_connect("/live") as live:
            self.assertEqual((await live.receive_json())["screen"], 0.4)
            for key, wanted in (("brighter", 0.45), ("dimmer", 0.4), ("dimmer", 0.35)):
                await live.send_str(key)
                for _ in range(20):
                    if (message := await live.receive_json())["screen"] == wanted:
                        break
                self.assertEqual(message["screen"], wanted)

    async def test_a_second_page_takes_nothing_from_the_first(self):
        self.scanner.grid.add((1, 1, 1), (3, 4, 0))
        self.assertEqual(len(self.scanner.cells(everything=True)), 1)
        self.assertEqual(len(self.scanner.cells()), 1)

    async def test_keys_reach_the_scanner(self):
        async with self.client.ws_connect("/live") as live:
            await live.send_str("calibrate")
            await live.send_str("no such thing")
            for _ in range(20):
                if (message := await live.receive_json())["phase"] == "tumble":
                    break
            self.assertEqual(message["phase"], "tumble")
            await live.send_str("cancel")
            await live.send_str("export")
            for _ in range(20):
                if (message := await live.receive_json())["note"] == "Nothing scanned yet":
                    break
            self.assertEqual(message["note"], "Nothing scanned yet")

    async def test_camera_and_sensors_run_only_while_a_page_is_open(self):
        self.assertEqual(self.session.running, 0)
        async with self.client.ws_connect("/live") as one:
            await one.receive_json()
            async with self.client.ws_connect("/live") as two:
                await two.receive_json()
                self.assertEqual(self.session.running, 1)
            await asyncio.sleep(0.2)
            self.assertEqual(self.session.running, 1)
        await asyncio.sleep(0.3)
        self.assertEqual(self.session.running, 0)

    async def test_reloading_does_not_restart_the_camera(self):
        async with self.client.ws_connect("/live") as page:
            await page.receive_json()
        async with self.client.ws_connect("/live") as page:
            await page.receive_json()
            await asyncio.sleep(0.2)
            self.assertEqual(self.session.running, 1)

    async def test_the_picture_is_sent_only_while_watched(self):
        async with self.client.ws_connect("/camera") as camera:
            await asyncio.sleep(0.05)
            self.assertEqual(self.preview.watching, 1)
            self.preview.offer(np.zeros((1080, 1920), np.uint8), {}, None, time.monotonic())
            self.assertEqual(await camera.receive_json(), {"tags": [], "cm": None})
            self.assertEqual((await camera.receive_bytes())[:2], b"\xff\xd8")
        await asyncio.sleep(0.1)
        self.assertEqual(self.preview.watching, 0)
        # Watching alone must not switch the camera on.
        self.assertEqual(self.session.running, 0)

    async def test_other_web_pages_are_refused(self):
        for headers in ({"Origin": "https://example.com"}, {"Host": "evil.example:8791"}):
            for path in ("/live", "/camera"):
                with self.assertRaises(WSServerHandshakeError):
                    await self.client.ws_connect(path, headers=headers)
        self.assertEqual(self.session.running, 0)


if __name__ == "__main__":
    unittest.main()
