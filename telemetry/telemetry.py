#!/usr/bin/env python3
"""Satellites, Wi-Fi and mobile signal from the phone, live, with one-shot location stamps.

Run `install` once, then `serve` and open http://localhost:8789 here.
`phone`, in another terminal, opens the phone's own page on it. `pull` copies stamps saved on the phone.
"""

import argparse
import asyncio
import contextlib
import hmac
import json
import os
import secrets
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import psutil
from aiohttp import ClientError, ClientSession, ClientTimeout, UnixConnector, web

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import catalog
import core
import lab
from phone import Phone, PhoneError

PORT = 8789
PACKAGE = "com.cmflab.telemetry"
SERVICE = f"{PACKAGE}/.TelemetryService"
# A file rather than a port, so no web page can reach the phone's side directly.
SOCKET = HERE / ".phone.sock"
PHONE_LOG = f"/sdcard/Android/data/{PACKAGE}/files/stamps.jsonl"
LOG = HERE / "stamps.jsonl"
STAMP_WAIT = 30
WARM_UP = 5
TUNNEL_CHECK = 3
PHONE_MAY = {"/phone", "/stream"}
PHONE_HEARS = ("constellation", "svid", "signal", "carrier_freq_hz", "cn0_dbhz", "used_in_fix")
CRAFT = catalog.load()
NOT_ANSWERING = "The phone app is not answering. Run `telemetry.py install` if it was never installed."


def open_link(phone=None):
    """Start the phone app's service and return the path of a socket that reaches it."""
    phone = phone or Phone()
    # The command returns before the service is listening.
    started = phone.shell(f"am start-foreground-service -n {SERVICE} 2>&1; "
                          "for i in $(seq 30); do grep -q @cmf_telemetry /proc/net/unix && exit; sleep 0.1; done; "
                          "echo not listening")
    if "Error" in started:
        raise PhoneError("The phone app is not installed. Run `telemetry.py install`.")
    if "not listening" in started:
        raise PhoneError(NOT_ANSWERING)
    phone._run("-s", phone.serial, "forward", f"localfilesystem:{SOCKET}", "localabstract:cmf_telemetry")
    return str(SOCKET)


async def phone_link():
    return await asyncio.to_thread(open_link)


def identify(satellite, craft):
    """Add which spacecraft it is and how far away it is right now."""
    known = craft.find(satellite["constellation"], satellite["svid"])
    # Without a place in the sky there is no elevation to work from.
    placed = satellite["x"] is not None
    distance = core.slant_range_km(satellite["elevation_deg"], known["altitude_km"]) if placed else None
    return satellite | known | {"range_km": distance and round(distance),
                                "travel_ms": distance and round(core.travel_ms(distance), 1)}


def describe(packet, jitter_ms, craft=CRAFT):
    """The packet as clients see it, with its stamp already formatted."""
    packet = packet | {"satellites": [identify(satellite, craft) for satellite in packet["satellites"]]}
    stamp = core.make_stamp(packet) if packet["fix"] else None
    wifi = packet["rf"]["wifi"]
    rf = packet["rf"] | {"wifi": wifi and wifi | {"jitter_ms": jitter_ms and round(jitter_ms, 1)}}
    return {"type": "packet", **packet, "rf": rf, "stamp": stamp, "markdown": stamp and core.to_markdown(stamp)}


def without_location(message):
    """What the page on the phone draws from, named field by field so that nothing new reaches it by accident."""
    if message["type"] != "packet":
        return message
    return {"type": "packet",
            "satellites": [{name: one[name] for name in PHONE_HEARS}
                           | {"azimuth_deg": None if one["x"] is None else one["azimuth_deg"]}
                           for one in message["satellites"]],
            "accuracy_m": message["fix"] and message["fix"]["accuracy_m"]}


def came_through_adb(request):
    """Whether the phone's end of the tunnel opened this connection, rather than something on the Mac."""
    port = request.transport.get_extra_info("peername")[1]
    for process in psutil.process_iter(["name"]):
        if process.info["name"] != "adb":
            continue
        try:
            if any(one.laddr and one.laddr.port == port for one in process.connections("tcp")):
                return True
        except psutil.NoSuchProcess:
            continue
        except psutil.Error:
            return True
    return False


def show_on_phone(secret):
    # Loaded here because `pull`, which the keeper runs, needs none of what the pad loads.
    from macropad import connect_phone, open_pad
    # This fails if another app holds the port, which would otherwise be handed the secret.
    phone = connect_phone(PORT)
    # Android hands the link to Chrome alone, and Chrome never sends the part after # to anyone.
    open_pad(phone, f"http://localhost:{PORT}/phone#{secret}", tab="cmf-telemetry")


def knows(request, secret):
    # Browsers cannot set headers on a socket, so the secret travels as its second protocol name.
    offered = [part.strip() for part in request.headers.get("Sec-WebSocket-Protocol", "").split(",")]
    given = offered[1] if len(offered) == 2 and offered[0] == "satellites" else ""
    return hmac.compare_digest(given.encode(errors="surrogateescape"), secret.encode())


def run_adb(*args):
    return subprocess.run(["adb", *args], capture_output=True, text=True, timeout=10).stdout


class Tunnel:
    """Lets the phone's browser open this server as its own localhost."""

    def __init__(self, adb=run_adb, model=None):
        self._adb, self._open, self._model = adb, None, model

    def check(self):
        """Cheap enough to repeat: it asks the phone for nothing unless the connection is new."""
        found = lab.attached(self._adb("devices", "-l"), self._model)
        if found and found[1] != self._open:
            self._adb("-s", found[0], "reverse", f"tcp:{PORT}", f"tcp:{PORT}")
            self._open = found[1]

    async def keep(self):
        while True:
            with contextlib.suppress(subprocess.SubprocessError, OSError):
                await asyncio.to_thread(self.check)
            await asyncio.sleep(TUNNEL_CHECK)


class Hub:
    """One stream from the phone shared by every client, open only while there are any."""

    def __init__(self, link, linger=15, retry=2):
        self._link, self.linger, self._retry = link, linger, retry
        self._clients = set()
        self._task = self._closing = None

    @contextlib.asynccontextmanager
    async def subscribe(self):
        queue = asyncio.Queue(maxsize=5)
        self._clients.add(queue)
        if self._closing:
            self._closing.cancel()
            self._closing = None
        if not self._task:
            self._task = asyncio.create_task(self._run())
        try:
            yield queue
        finally:
            self._clients.discard(queue)
            if not self._clients:
                # Starting the satellite receiver afresh takes seconds, so a client that polls keeps it warm.
                self._closing = asyncio.get_running_loop().call_later(self.linger, self._stop)

    def _stop(self):
        if self._task:
            self._task.cancel()
        self._task = self._closing = None

    async def close(self):
        if self._closing:
            self._closing.cancel()
        task = self._task
        self._stop()
        if task:
            await asyncio.gather(task, return_exceptions=True)

    def _send(self, message):
        for queue in self._clients:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(message)

    async def _run(self):
        while True:
            reason = NOT_ANSWERING
            try:
                await self._read(await self._link())
            except PhoneError as error:
                reason = str(error)
            except (ClientError, OSError, TimeoutError, ValueError):
                pass
            self._send({"type": "status", "connected": False, "message": reason})
            await asyncio.sleep(self._retry)

    async def _read(self, path):
        jitter = core.Jitter()
        timeout = ClientTimeout(total=None, sock_connect=5, sock_read=10)
        async with ClientSession(connector=UnixConnector(path), timeout=timeout, read_bufsize=2**18) as session:
            async with session.get("http://phone/stream") as reply:
                async for line in reply.content:
                    received = time.monotonic() * 1000
                    try:
                        packet = core.parse_packet(line)
                    except core.PacketError:
                        continue
                    late = jitter.add(packet["sent_ms"], received) if packet["sent_ms"] is not None else None
                    self._send(describe(packet, late))

    async def stamp(self):
        path = await self._link()
        timeout = ClientTimeout(total=STAMP_WAIT + 10)
        try:
            async with ClientSession(connector=UnixConnector(path), timeout=timeout) as session:
                async with session.get(f"http://phone/stamp?wait={STAMP_WAIT}") as reply:
                    packet = core.parse_packet(await reply.text())
        except (ClientError, OSError, TimeoutError, core.PacketError):
            raise PhoneError(NOT_ANSWERING)
        if not packet["fix"]:
            raise PhoneError("No position found. Move the phone to a window or under open sky and try again.")
        return core.make_stamp(packet)


@web.middleware
async def own_page_only(request, handler):
    """Refuse other web pages. Tools such as curl send none of these headers and are let through."""
    port = request.transport.get_extra_info("sockname")[1]
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
    origin = request.headers.get("Origin")
    followed_link = request.path in ("/", "/phone") and request.headers.get("Sec-Fetch-Dest") == "document"
    if (request.host not in hosts or origin and origin.removeprefix("http://") not in hosts
            or request.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin") and not followed_link):
        raise web.HTTPForbidden()
    return await handler(request)


def make_app(hub, from_phone=came_through_adb, show=show_on_phone):
    secret = secrets.token_urlsafe(16)

    @web.middleware
    async def limit_phone(request, handler):
        # Any app on the phone can use the tunnel, even one without permission to know the location, and so can its Wi-Fi.
        request["phone"] = await asyncio.to_thread(from_phone, request)
        if request["phone"] and request.path not in PHONE_MAY:
            raise web.HTTPForbidden()
        return await handler(request)

    def unavailable(error):
        return web.json_response({"error": str(error)}, status=503)

    async def index(request):
        return web.FileResponse(HERE / "dashboard.html", headers={"Cache-Control": "no-store"})

    async def phone_page(request):
        return web.FileResponse(HERE / "phone.html", headers={"Cache-Control": "no-store"})

    async def open_on_phone(request):
        try:
            await asyncio.to_thread(show, secret)
        except PhoneError as error:
            return unavailable(error)
        return web.json_response({})

    async def stamp(request):
        try:
            found = await hub.stamp()
        except PhoneError as error:
            return unavailable(error)
        return web.json_response({"stamp": found, "markdown": core.to_markdown(found)})

    async def latest(request):
        # The first packets after a cold start come before the phone has any satellites or cell to report.
        give_up = time.monotonic() + WARM_UP
        async with hub.subscribe() as queue:
            while True:
                message = await queue.get()
                if message["type"] == "status" or message["satellites"] or time.monotonic() > give_up:
                    break
        if message["type"] == "status":
            return unavailable(message["message"])
        return web.json_response(message)

    async def stream(request):
        # Any app on the phone can ask, and so can anyone on its Wi-Fi, because adb opens the port to both.
        # Where satellites stand at a known time says where the phone is.
        if request["phone"] and not knows(request, secret):
            raise web.HTTPForbidden()
        socket = web.WebSocketResponse(protocols=("satellites",), heartbeat=10)
        await socket.prepare(request)

        async def forward(queue):
            with contextlib.suppress(ConnectionError):
                while True:
                    message = await queue.get()
                    await socket.send_json(without_location(message) if request["phone"] else message)

        async with hub.subscribe() as queue:
            sender = asyncio.create_task(forward(queue))
            try:
                async for _ in socket:
                    pass
            finally:
                sender.cancel()
        return socket

    async def close(app):
        await hub.close()

    app = web.Application(middlewares=[own_page_only, limit_phone])
    app.add_routes([web.get("/", index), web.get("/phone", phone_page), web.get("/stamp", stamp), web.get("/telemetry", latest),
                    web.get("/stream", stream), web.post("/open", open_on_phone)])
    app.on_shutdown.append(close)
    return app


def pull(shell, log=LOG):
    """Copy stamps the Mac does not have yet. The phone's own log is left as it is."""
    incoming = shell(f"cat {PHONE_LOG} 2>/dev/null || true")
    added = core.new_stamps(log.read_text() if log.exists() else "", incoming)
    if added:
        with open(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as file:
            file.writelines(line + "\n" for line in added)
    return len(added)


async def serve():
    runner = web.AppRunner(make_app(Hub(phone_link)), shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    print(f"http://localhost:{PORT}", flush=True)
    done = asyncio.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(name, done.set)
    tunnel = asyncio.create_task(Tunnel(model=lab.load().model).keep())
    await done.wait()
    tunnel.cancel()
    await runner.cleanup()


def open_page():
    """Ask the running server, because only it knows this run's secret."""
    try:
        urllib.request.urlopen(urllib.request.Request(f"http://localhost:{PORT}/open", method="POST"), timeout=40).close()
    except urllib.error.HTTPError as error:
        raise PhoneError(json.load(error)["error"] if error.code == 503 else str(error))
    except OSError:
        raise PhoneError("The server is not running. Start it with `telemetry.py`, then run this again.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="serve", choices=["serve", "phone", "pull", "install"])
    command = parser.parse_args().command
    try:
        if command == "serve":
            asyncio.run(serve())
        elif command == "phone":
            open_page()
        elif command == "pull":
            print(f"{pull(Phone().shell)} new stamps")
        else:
            from android.build import install
            install(Phone())
    except PhoneError as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
