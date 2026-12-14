import asyncio
import contextlib
import json
import os
import socket
import stat
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import psutil
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

import lab
import telemetry
from phone import PhoneError
from test_core import packet


class FakePhone:
    """The phone app's side of the socket: /stream sends a line at a time, /stamp answers once."""

    def __init__(self, path):
        self.path = path
        self.streams, self.opened = 0, 0
        self.lines = [json.dumps(packet())]
        self.stamp = web.json_response(packet())
        self.online = True
        self.drop_after = None

    async def start(self):
        app = web.Application()
        app.add_routes([web.get("/stream", self._stream), web.get("/stamp", self._stamp)])
        self._runner = web.AppRunner(app, handler_cancellation=True)
        await self._runner.setup()
        await web.UnixSite(self._runner, self.path).start()

    async def stop(self):
        await self._runner.cleanup()

    async def link(self):
        if not self.online:
            raise PhoneError("The phone is offline.")
        return self.path

    async def _stream(self, request):
        response = web.StreamResponse()
        await response.prepare(request)
        self.streams += 1
        self.opened += 1
        try:
            sent = 0
            while self.drop_after is None or sent < self.drop_after:
                for line in self.lines:
                    await response.write(line.encode() + b"\n")
                sent += 1
                await asyncio.sleep(0.01)
        finally:
            self.streams -= 1
        return response

    async def _stamp(self, request):
        return self.stamp


class ServerCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(dir="/tmp")
        self.phone = FakePhone(os.path.join(self.folder.name, "s"))
        await self.phone.start()
        self.hub = telemetry.Hub(self.phone.link, linger=0.05, retry=0.02)
        self.from_phone, self.shown = False, []
        app = telemetry.make_app(self.hub, from_phone=lambda request: self.from_phone, show=self.shown.append)
        self.client = TestClient(TestServer(app, host="127.0.0.1"))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.phone.stop()
        self.folder.cleanup()

    async def secret(self):
        """What the Mac puts in the link when it opens the page on the phone."""
        was, self.from_phone = self.from_phone, False
        self.assertEqual((await self.client.post("/open")).status, 200)
        self.from_phone = was
        return self.shown[-1]

    @contextlib.asynccontextmanager
    async def phone_page(self, secret):
        async with self.client.ws_connect("/stream") as socket:
            challenge = (await socket.receive_json())["challenge"]
            await socket.send_str(lab.proof(secret, challenge))
            yield socket

    async def until(self, condition):
        async with asyncio.timeout(2):
            while not condition():
                await asyncio.sleep(0.005)

    async def packets(self, socket, count=1):
        found = []
        async with asyncio.timeout(2):
            while len(found) < count:
                message = json.loads((await socket.receive()).data)
                if message["type"] == "packet":
                    found.append(message)
        return found


class Stream(ServerCase):
    async def test_sends_packets_with_the_stamp_ready_to_copy(self):
        async with self.client.ws_connect("/stream") as socket:
            first = (await self.packets(socket))[0]
        self.assertEqual(first["rf"]["cell"]["band"], "n78")
        self.assertEqual(first["stamp"]["lat"], 37.774999)
        self.assertTrue(first["markdown"].startswith("---\ntimestamp: "))
        self.assertIn("jitter_ms", first["rf"]["wifi"])

    async def test_no_position_yet_still_streams_the_rest(self):
        self.phone.lines = [json.dumps(packet(fix=None))]
        async with self.client.ws_connect("/stream") as socket:
            first = (await self.packets(socket))[0]
        self.assertIsNone(first["stamp"])
        self.assertIsNone(first["markdown"])
        self.assertEqual(len(first["satellites"]), 1)

    async def test_the_phone_is_only_asked_while_someone_is_listening(self):
        self.assertEqual(self.phone.opened, 0)
        async with self.client.ws_connect("/stream") as one, self.client.ws_connect("/stream") as two:
            await self.packets(one)
            await self.packets(two)
            self.assertEqual(self.phone.opened, 1)
        await self.until(lambda: self.phone.streams == 0)

    async def test_a_quick_return_reuses_the_stream(self):
        self.hub.linger = 1
        for _ in range(3):
            async with self.client.ws_connect("/stream") as socket:
                await self.packets(socket)
        self.assertEqual(self.phone.opened, 1)

    async def test_a_bad_line_is_skipped(self):
        self.phone.lines = ["nonsense", json.dumps(packet())]
        async with self.client.ws_connect("/stream") as socket:
            self.assertEqual(len(await self.packets(socket, 3)), 3)
        self.assertEqual(self.phone.opened, 1)

    async def test_says_why_it_is_silent_and_recovers(self):
        self.phone.online = False
        async with self.client.ws_connect("/stream") as socket:
            message = json.loads((await socket.receive()).data)
            self.assertEqual(message, {"type": "status", "connected": False, "message": "The phone is offline."})
            self.phone.online = True
            await self.packets(socket)

    async def test_reconnects_when_the_phone_drops(self):
        self.phone.drop_after = 1
        async with self.client.ws_connect("/stream") as socket:
            await self.packets(socket, 3)
        self.assertGreaterEqual(self.phone.opened, 3)


class TwoScreens(ServerCase):
    """The Mac dashboard and the phone page share one stream from the phone."""

    async def test_closing_one_leaves_the_other_running(self):
        async with self.client.ws_connect("/stream") as mac:
            secret = await self.secret()
            self.from_phone = True
            async with self.phone_page(secret) as phone:
                await self.packets(mac)
                await self.packets(phone)
            await asyncio.sleep(3 * self.hub.linger)
            await self.packets(mac, 3)
            self.assertEqual((self.phone.streams, self.phone.opened), (1, 1))
        await self.until(lambda: self.phone.streams == 0)

    async def test_the_receiver_sleeps_only_after_both_close_and_the_wait_is_over(self):
        self.hub.linger = 0.3
        one, two = await self.client.ws_connect("/stream"), await self.client.ws_connect("/stream")
        await self.packets(two)
        await one.close()
        await two.close()
        await asyncio.sleep(0.1)
        self.assertEqual(self.phone.streams, 1)
        await self.until(lambda: self.phone.streams == 0)

    async def test_coming_back_during_the_wait_cancels_it(self):
        self.hub.linger = 0.1
        for _ in range(2):
            async with self.client.ws_connect("/stream") as socket:
                await self.packets(socket)
        async with self.client.ws_connect("/stream") as socket:
            await asyncio.sleep(0.25)
            await self.packets(socket, 2)
            self.assertEqual(self.phone.opened, 1)


class PhonePage(ServerCase):
    """Any app on the phone can use the tunnel, so it must not reveal where the phone is."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.from_phone = True

    async def test_the_phone_gets_its_page(self):
        self.assertEqual((await self.client.get("/phone")).status, 200)

    async def test_nothing_else_is_served_to_the_phone(self):
        for path in ("/", "/stamp", "/telemetry"):
            self.assertEqual((await self.client.get(path)).status, 403, path)
        self.assertEqual((await self.client.post("/open")).status, 403)
        self.assertEqual((self.phone.opened, self.shown), (0, []))

    async def test_other_apps_on_the_phone_hear_nothing(self):
        secret = await self.secret()
        overheard = lab.proof(secret, "an earlier challenge")
        for answer in ("", "guess", "pässword", secret, overheard):
            with self.subTest(answer=len(answer)):
                async with self.client.ws_connect("/stream") as socket:
                    self.assertEqual((await socket.receive_json())["type"], "challenge")
                    await socket.send_str(answer)
                    self.assertEqual((await socket.receive()).type, WSMsgType.CLOSE)
                    self.assertEqual(socket.close_code, lab.REFUSED)
        self.assertEqual(self.phone.opened, 0)

    async def test_an_app_that_never_answers_is_let_go(self):
        with unittest.mock.patch.object(lab, "ANSWER_SECONDS", 0.05):
            async with self.client.ws_connect("/stream") as socket, asyncio.timeout(2):
                await socket.receive_json()
                self.assertEqual((await socket.receive()).type, WSMsgType.CLOSE)
        self.assertEqual(self.phone.opened, 0)

    async def test_each_run_has_its_own_secret(self):
        first = await self.secret()
        self.assertGreaterEqual(len(first), 20)
        another = telemetry.make_app(self.hub, from_phone=lambda request: False, show=self.shown.append)
        async with TestClient(TestServer(another, host="127.0.0.1")) as client:
            await client.post("/open")
        self.assertNotEqual(self.shown[-1], first)

    async def test_the_secret_is_never_served(self):
        secret = await self.secret()
        self.assertNotIn(secret, await (await self.client.get("/phone")).text())
        self.from_phone = False
        self.assertNotIn(secret, await (await self.client.post("/open")).text())

    async def test_another_web_page_cannot_open_it(self):
        self.from_phone = False
        refused = await self.client.post("/open", headers={"Origin": "http://example.com"})
        self.assertEqual((refused.status, self.shown), (403, []))

    async def test_its_stream_has_the_satellites_but_no_position_or_network(self):
        async with self.phone_page(await self.secret()) as socket:
            sent = (await self.packets(socket))[0]
        self.assertEqual(set(sent), {"type", "satellites", "accuracy_m"})
        self.assertEqual(sent["accuracy_m"], 4.04)
        self.assertEqual(sent["satellites"][0]["svid"], 12)
        self.assertEqual(sent["satellites"][0]["azimuth_deg"], 90.0)
        self.assertEqual(set(sent["satellites"][0]),
                         {"constellation", "svid", "signal", "carrier_freq_hz", "cn0_dbhz", "used_in_fix", "azimuth_deg"})

    async def test_the_mac_can_open_the_same_page(self):
        self.from_phone = False
        self.assertEqual((await self.client.get("/phone")).status, 200)


class SecretLink(unittest.TestCase):
    def show(self, reverse_error=None):
        ran = []

        def adb(*args):
            ran.append(" ".join(args))
            if "reverse" in args and reverse_error:
                raise PhoneError(reverse_error)
            return b""
        with unittest.mock.patch.dict(os.environ, {"PHONE_SERIAL": "fake"}), \
                unittest.mock.patch.object(telemetry.Phone, "_run", staticmethod(adb)):
            try:
                telemetry.show_on_phone("s3cret")
            finally:
                self.ran = ran

    def test_the_tunnel_is_there_before_the_secret_is_sent(self):
        self.show()
        self.assertEqual(self.ran[0], "-s fake reverse tcp:8789 tcp:8789")
        self.assertRegex(self.ran[1], r"http://[0-9a-f]{16}\.localhost:8789/phone#s3cret")

    def test_the_secret_stays_here_when_another_app_holds_the_port(self):
        with self.assertRaisesRegex(PhoneError, "Address already in use"):
            self.show("cannot bind listener: Address already in use")
        self.assertNotIn("s3cret", " ".join(self.ran))


class TellingThemApart(unittest.TestCase):
    """Which program opened a connection, using a real one."""

    def ask(self, name):
        with socket.create_server(("127.0.0.1", 0)) as server:
            with socket.create_connection(server.getsockname()) as client:
                peer = unittest.mock.Mock()
                peer.transport.get_extra_info.return_value = client.getsockname()
                me = unittest.mock.Mock(wraps=psutil.Process(), info={"name": name})
                with unittest.mock.patch.object(psutil, "process_iter", return_value=[me]):
                    return telemetry.came_through_adb(peer)

    def test_a_connection_held_by_adb_is_the_phone(self):
        self.assertTrue(self.ask("adb"))

    def test_any_other_program_is_the_mac(self):
        self.assertFalse(self.ask("Google Chrome"))

    def test_when_adb_cannot_be_inspected_assume_the_phone(self):
        locked = unittest.mock.Mock(info={"name": "adb"})
        locked.connections.side_effect = psutil.AccessDenied(1)
        with unittest.mock.patch.object(psutil, "process_iter", return_value=[locked]):
            self.assertTrue(telemetry.came_through_adb(unittest.mock.MagicMock()))


class Tunnel(unittest.TestCase):
    LINE = "adb-1._adb-tls-connect._tcp  device product:x model:A015 device:y transport_id:{}\n"

    def setUp(self):
        self.listing, self.ran = "", []
        self.tunnel = telemetry.Tunnel(lambda *args: self.listing if args[0] == "devices" else self.ran.append(args),
                                       model="A015")

    def test_opens_once_per_connection(self):
        self.tunnel.check()
        self.assertEqual(self.ran, [])
        self.listing = "List of devices attached\n" + self.LINE.format(4)
        for _ in range(3):
            self.tunnel.check()
        self.assertEqual(self.ran, [("-s", "adb-1._adb-tls-connect._tcp", "reverse", "tcp:8789", "tcp:8789")])

    def test_opens_again_after_a_reconnect_too_quick_to_notice(self):
        for transport in (4, 5):
            self.listing = self.LINE.format(transport)
            self.tunnel.check()
        self.assertEqual(len(self.ran), 2)

    def test_ignores_other_devices_and_lost_connections(self):
        for line in (self.LINE.format(4).replace("A015", "Pixel"), self.LINE.format(4).replace("device ", "offline ", 1)):
            self.listing = line
            self.tunnel.check()
        self.assertEqual(self.ran, [])


class Rest(ServerCase):
    async def test_stamp(self):
        reply = await self.client.get("/stamp")
        body = await reply.json()
        self.assertEqual(reply.status, 200)
        self.assertEqual(body["stamp"]["satellites_used"], 1)
        self.assertEqual(body["markdown"].count("---"), 2)

    async def test_stamp_without_a_fix_explains_itself(self):
        self.phone.stamp = web.json_response(packet(fix=None))
        reply = await self.client.get("/stamp")
        self.assertEqual(reply.status, 503)
        self.assertIn("sky", (await reply.json())["error"])

    async def test_stamp_while_the_phone_is_offline(self):
        self.phone.online = False
        reply = await self.client.get("/stamp")
        self.assertEqual((reply.status, (await reply.json())["error"]), (503, "The phone is offline."))

    async def test_stamp_when_the_app_is_not_listening(self):
        await self.phone.stop()
        self.assertEqual((await self.client.get("/stamp")).status, 503)

    async def test_telemetry_returns_one_packet_then_lets_go(self):
        body = await (await self.client.get("/telemetry")).json()
        self.assertEqual(body["fix"]["provider"], "gps")
        await self.until(lambda: self.phone.streams == 0)

    async def test_telemetry_waits_for_the_receiver_to_warm_up(self):
        self.phone.lines = [json.dumps(packet(satellites=[]))] * 3 + [json.dumps(packet())]
        self.assertEqual(len((await (await self.client.get("/telemetry")).json())["satellites"]), 1)

    async def test_telemetry_does_not_wait_forever_for_satellites(self):
        self.phone.lines = [json.dumps(packet(satellites=[]))]
        with unittest.mock.patch.object(telemetry, "WARM_UP", 0.05):
            self.assertEqual((await (await self.client.get("/telemetry")).json())["satellites"], [])

    async def test_telemetry_offline(self):
        self.phone.online = False
        self.assertEqual((await self.client.get("/telemetry")).status, 503)

    async def test_dashboard(self):
        reply = await self.client.get("/")
        self.assertIn("text/html", reply.headers["Content-Type"])


class Strangers(ServerCase):
    """A location must not be readable by whatever web page happens to be open on the Mac."""

    async def test_other_sites_are_refused(self):
        for path in ("/", "/stamp", "/telemetry", "/stream"):
            for headers in ({"Host": "evil.example"}, {"Origin": "https://evil.example"},
                            {"Sec-Fetch-Site": "cross-site"}):
                with self.subTest(path=path, headers=headers):
                    self.assertEqual((await self.client.get(path, headers=headers)).status, 403)
        self.assertEqual(self.phone.opened, 0)

    async def test_a_link_from_elsewhere_opens_the_page_but_not_the_data(self):
        link = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        self.assertEqual((await self.client.get("/", headers=link)).status, 200)
        self.assertEqual((await self.client.get("/stamp", headers=link)).status, 403)
        self.assertEqual((await self.client.get("/", headers=link | {"Sec-Fetch-Dest": "iframe"})).status, 403)

    async def test_its_own_page_is_allowed(self):
        own = f"http://127.0.0.1:{self.client.port}"
        async with self.client.ws_connect("/stream", headers={"Origin": own, "Sec-Fetch-Site": "same-origin"}) as socket:
            self.assertEqual((await self.packets(socket))[0]["type"], "packet")

    async def test_its_own_page_is_allowed_at_a_fresh_address(self):
        host = lab.fresh_address(self.client.port)
        self.assertEqual((await self.client.get("/phone", headers={"Host": host})).status, 200)
        async with self.client.ws_connect("/stream", headers={"Host": host, "Origin": f"http://{host}"}) as socket:
            self.assertEqual((await self.packets(socket))[0]["type"], "packet")


class FakeAdbPhone:
    serial = "phone"

    def __init__(self, answer=""):
        self.answer, self.ran = answer, []

    def shell(self, command):
        self.ran.append(command)
        return self.answer

    def _run(self, *args):
        self.ran.append(args)


class Link(unittest.TestCase):
    def test_starts_the_service_then_forwards_to_its_private_socket(self):
        phone = FakeAdbPhone("Starting service: Intent { }\n")
        self.assertEqual(telemetry.open_link(phone), str(telemetry.SOCKET))
        self.assertTrue(phone.ran[0].startswith("am start-foreground-service -n com.cmflab.telemetry/.TelemetryService"))
        self.assertEqual(phone.ran[1], ("-s", "phone", "forward", f"localfilesystem:{telemetry.SOCKET}",
                                        "localabstract:cmf_telemetry"))

    def test_says_when_the_app_is_missing(self):
        with self.assertRaisesRegex(PhoneError, "not installed"):
            telemetry.open_link(FakeAdbPhone("Error: Not found; no service started.\n"))

    def test_says_when_the_service_never_listens(self):
        with self.assertRaisesRegex(PhoneError, "not answering"):
            telemetry.open_link(FakeAdbPhone("Starting service\nnot listening\n"))


class Pull(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "stamps.jsonl"

    def line(self, name):
        return json.dumps({"id": name} | packet()) + "\n"

    def test_keeps_a_private_copy_and_never_repeats(self):
        self.assertEqual(telemetry.pull(lambda command: self.line("a"), self.log), 1)
        self.assertEqual(telemetry.pull(lambda command: self.line("a") + self.line("b"), self.log), 1)
        self.assertEqual(len(self.log.read_text().splitlines()), 2)
        self.assertEqual(stat.S_IMODE(self.log.stat().st_mode), 0o600)

    def test_nothing_on_the_phone_yet(self):
        self.assertEqual(telemetry.pull(lambda command: "", self.log), 0)
        self.assertFalse(self.log.exists())

    def test_only_reads_on_the_phone(self):
        commands = []
        telemetry.pull(lambda command: commands.append(command) or "", self.log)
        self.assertEqual(commands, ["cat /sdcard/Android/data/com.cmflab.telemetry/files/stamps.jsonl 2>/dev/null || true"])


if __name__ == "__main__":
    unittest.main()
