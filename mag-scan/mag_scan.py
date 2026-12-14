#!/usr/bin/env python3
"""A live map of magnets, steel and mains wiring, from the phone's compass and this Mac's camera.

Run it and open http://localhost:8791. The camera and the phone's sensors run only while that page is open.
"""

import argparse
import asyncio
import contextlib
import json
import math
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import cv2
from aiohttp import web

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import field
import lab
import tracking
from tomograph import Scanner

PORT = 8791
APP = "com.cmflab.magscan"
SOCKET = HERE / ".phone.sock"
RECORD = struct.Struct(">cqq6f")
# Wi-Fi can stall for seconds as the phone is carried about. What was held up arrives afterwards.
PATIENCE = 8
# Side of a tag and distance between their middles, in mm, until the app has said how large it drew them.
BOARD_MM = 54.07, 69.52
KEYS = {"calibrate", "tare", "cancel", "clear", "pause", "magnet"}
NUDGES = {"dimmer": -0.05, "brighter": 0.05}


# The phone

def adb(*args):
    return subprocess.run(["adb", *args], capture_output=True, text=True, timeout=8).stdout


def measured(phone, inches):
    """What the app says, with its tags in mm: by the screen's true diagonal, or else the density Android reports."""
    if "tag_px" not in phone:
        return phone
    mm = 25.4 * inches / math.hypot(*phone["screen_px"]) if inches else 25.4 / phone["dpi"]
    return phone | {"tag_mm": phone["tag_px"] * mm, "apart_mm": phone["apart_px"] * mm}


def follow(link, scanner, period_us, screen, inches=None):
    """Pass on everything the phone sends. Ends only by raising ConnectionError or TimeoutError."""
    clock = tracking.Clock()
    with link, link.makefile("rb") as stream:
        link.settimeout(PATIENCE)
        link.sendall(f"{period_us}\n{screen:.2f}\n".encode())
        head = stream.readline()
        if not head:
            raise ConnectionError("The app is not open")
        scanner.connected(measured(json.loads(head), inches))
        while len(record := stream.read(RECORD.size)) == RECORD.size:
            kind, happened, sent, *values = RECORD.unpack(record)
            clock.add(sent / 1e9, time.monotonic())
            when = clock.to_mac(happened / 1e9)
            if kind == b"M":
                scanner.reading(when, tuple(values[:3]))
            else:
                scanner.turn(when, tuple(values[:4]))
    raise ConnectionError("The phone hung up")


class PhoneLink:
    """Keeps the phone's readings coming, through Wi-Fi drops."""

    def __init__(self, scanner, phone=lab.Settings()):
        self._scanner, self.trouble, self._link, self.screen = scanner, "", None, 0.4
        self._phone = phone

    def nudge(self, step):
        """Make the phone's screen brighter or dimmer, now or as soon as it is back."""
        self.screen = round(min(1, max(0.05, self.screen + step)), 2)
        if self._link:
            with contextlib.suppress(OSError):
                self._link.sendall(f"{self.screen:.2f}\n".encode())

    def run(self, stopped):
        opened = False
        while not stopped.is_set():
            try:
                found = lab.attached(adb("devices", "-l"), self._phone.model)
                if not found:
                    raise ConnectionError("The phone is not connected")
                if not opened:
                    self._open_app(found[0])
                    # Only once, so that leaving the app on purpose does not bring it back.
                    opened = True
                self._connect(found[0])
            except ConnectionError as error:
                self.trouble = str(error)
            except (OSError, ValueError, subprocess.SubprocessError):
                self.trouble = "Lost the phone, trying again"
            stopped.wait(1)
        self.trouble = ""

    def _open_app(self, serial):
        if "isKeyguardShowing=true" in adb("-s", serial, "shell", "dumpsys window | grep isKeyguardShowing"):
            raise ConnectionError("Unlock the phone")
        if f"{APP}/" not in adb("-s", serial, "shell", "dumpsys window | grep mCurrentFocus"):
            adb("-s", serial, "shell", f"am start -n {APP}/.MainActivity")
            time.sleep(1)

    def _connect(self, serial):
        # adb makes the file only for a link it does not already know, so make it forget the last one first.
        adb("forward", "--remove", f"localfilesystem:{SOCKET}")
        SOCKET.unlink(missing_ok=True)
        # A file rather than a port, so that no web page can reach it.
        adb("-s", serial, "forward", f"localfilesystem:{SOCKET}", "localabstract:cmf_mag")
        self._link = socket.socket(socket.AF_UNIX)
        self._link.settimeout(3)
        self._link.connect(str(SOCKET))
        self.trouble = ""
        try:
            follow(self._link, self._scanner, field.best_period_us(self._scanner.mains), self.screen,
                   self._phone.screen_inches)
        except ConnectionError:
            raise ConnectionError("Open CmfMag on the phone") from None

    def hang_up(self):
        if self._link:
            with contextlib.suppress(OSError):
                self._link.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(subprocess.SubprocessError, OSError):
            adb("forward", "--remove", f"localfilesystem:{SOCKET}")


# The camera

def built_in(cameras):
    """OpenCV numbers cameras by sorted identity. Choosing by name keeps a nearby iPhone's camera from being woken."""
    names = [name for _, name in sorted(cameras)]
    return next((n for n, name in enumerate(names) if "MacBook" in name or "FaceTime" in name), None)


class Preview:
    """A small grey picture for the page, mirrored so that moving right looks like moving right."""
    WIDTH, SPACING, QUALITY = 480, 0.06, 70

    def __init__(self):
        self.watching, self.latest, self._made = 0, None, float("-inf")

    def offer(self, grey, tags, distance, now):
        if not self.watching or now - self._made < self.SPACING:
            return
        self._made = now
        height, width = grey.shape
        small = cv2.flip(cv2.resize(grey, (self.WIDTH, round(self.WIDTH * height / width)),
                                    interpolation=cv2.INTER_AREA), 1)
        outlines = [[[round(1 - float(x) / width, 4), round(float(y) / height, 4)] for x, y in corners]
                    for corners in tags.values()]
        self.latest = ({"tags": outlines, "cm": None if distance is None else round(distance)},
                       cv2.imencode(".jpg", small, (cv2.IMWRITE_JPEG_QUALITY, self.QUALITY))[1].tobytes())


class Camera:
    def __init__(self, scanner, preview, number=None):
        self._scanner, self._preview, self._number, self.trouble = scanner, preview, number, ""

    def _refusal(self):
        """Why the camera may not be used, or nothing."""
        import AVFoundation as av
        status = av.AVCaptureDevice.authorizationStatusForMediaType_(av.AVMediaTypeVideo)
        if status == av.AVAuthorizationStatusNotDetermined and not self._asked:
            self._asked = True
            av.AVCaptureDevice.requestAccessForMediaType_completionHandler_(av.AVMediaTypeVideo, lambda granted: None)
        if status == av.AVAuthorizationStatusAuthorized:
            return ""
        if status == av.AVAuthorizationStatusNotDetermined:
            return "Press Allow in the camera window macOS has opened"
        return "Allow the camera for your terminal app in System Settings, Privacy"

    def _choose(self):
        import AVFoundation as av
        return built_in([(device.uniqueID(), device.localizedName())
                         for device in av.AVCaptureDevice.devicesWithMediaType_(av.AVMediaTypeVideo)])

    def run(self, stopped):
        self._asked = False
        while not stopped.is_set():
            if refusal := self._refusal():
                self.trouble = refusal
            elif (number := self._choose() if self._number is None else self._number) is None:
                self.trouble = "No built-in camera found. Start again with --camera"
            else:
                self._watch(number, stopped)
            stopped.wait(1)
        self.trouble = ""

    def _watch(self, number, stopped):
        camera = cv2.VideoCapture(number, cv2.CAP_AVFOUNDATION)
        camera.set(cv2.CAP_PROP_FRAME_WIDTH, tracking.PICTURE[1])
        camera.set(cv2.CAP_PROP_FRAME_HEIGHT, tracking.PICTURE[0])
        finder = tracking.Finder()
        try:
            while not stopped.is_set():
                good, frame = camera.read()
                if not good:
                    self.trouble = "The camera gives no picture"
                    return
                arrived = time.monotonic()
                self.trouble = ""
                grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                tags = finder.find(grey)
                self._preview.offer(grey, tags, self._scanner.sight(arrived, tags, grey.shape), arrived)
        finally:
            camera.release()
            self._preview.latest = None


class Session:
    """The camera and the phone together."""

    def __init__(self, scanner, preview, camera=None, phone=lab.Settings()):
        self._parts = [PhoneLink(scanner, phone), Camera(scanner, preview, camera)]
        self._threads, self._stopped = [], None

    @property
    def trouble(self):
        return next((part.trouble for part in self._parts if part.trouble), "")

    @property
    def screen(self):
        return self._parts[0].screen

    def nudge(self, step):
        self._parts[0].nudge(step)

    def start(self):
        self._stopped = threading.Event()
        self._threads = [threading.Thread(target=part.run, args=(self._stopped,), daemon=True) for part in self._parts]
        for thread in self._threads:
            thread.start()

    def stop(self):
        self._stopped.set()
        self._parts[0].hang_up()
        for thread in self._threads:
            thread.join(timeout=10)


# The page

@web.middleware
async def own_page_only(request, handler):
    """Any web page may try to connect to localhost, so refuse all but this server's own."""
    port = request.transport.get_extra_info("sockname")[1]
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
    origin = request.headers.get("Origin")
    if request.host not in hosts or origin and origin.removeprefix("http://") not in hosts:
        raise web.HTTPForbidden()
    return await handler(request)


def snapshot(scanner, session, now, body, everything=False):
    """What the page draws from, with only the cubes that changed unless it needs them all."""
    tags = [scanner.phone.get(name, usual) for name, usual in zip(("tag_mm", "apart_mm"), BOARD_MM)]
    return {**scanner.state(now), "trouble": session.trouble, "screen": session.screen, "body": body, "tags": tags,
            "cells": scanner.cells(everything)}


def make_app(scanner, session, preview, scans, linger=3, body=lab.Settings().body_mm):
    pages, watchers, running, turn = set(), set(), False, asyncio.Lock()
    picture, drawn = None, scanner.scanned()

    async def settle():
        """Start or stop to match whether anyone is looking."""
        nonlocal running
        async with turn:
            if bool(pages) != running:
                running = bool(pages)
                await asyncio.to_thread(session.start if running else session.stop)

    def message(everything=False):
        return {**snapshot(scanner, session, time.monotonic(), body, everything), **({"picture": picture} if everything else {})}

    async def send_all(sent):
        text = json.dumps(sent)
        for page in list(pages):
            with contextlib.suppress(ConnectionError):
                await page.send_str(text)

    async def broadcast():
        while True:
            await asyncio.sleep(0.033)
            if pages:
                await send_all(message())

    async def redraw():
        """Slower than the rest, because it looks at the whole scan each time."""
        nonlocal picture, drawn
        while True:
            await asyncio.sleep(0.3)
            if pages and (now := scanner.scanned()) != drawn:
                picture, drawn = await asyncio.to_thread(scanner.picture), now
                await send_all({**message(), "picture": picture})

    async def index(request):
        return web.FileResponse(HERE / "dashboard.html", headers={"Cache-Control": "no-store"})

    async def live(request):
        page = web.WebSocketResponse(heartbeat=10)
        await page.prepare(request)
        await page.send_json(message(everything=True))
        pages.add(page)
        await settle()
        try:
            async for sent in page:
                if sent.data in KEYS:
                    scanner.command(sent.data)
                elif sent.data in NUDGES:
                    await asyncio.to_thread(session.nudge, NUDGES[sent.data])
                elif sent.data == "export":
                    await asyncio.to_thread(scanner.export, scans)
        finally:
            pages.discard(page)
            # A reload leaves and comes straight back, and the camera takes a second to start.
            asyncio.get_running_loop().call_later(linger, lambda: asyncio.ensure_future(settle()))
        return page

    async def camera(request):
        page = web.WebSocketResponse(heartbeat=10)
        await page.prepare(request)

        async def send():
            sent = None
            with contextlib.suppress(ConnectionError):
                while True:
                    if (latest := preview.latest) is not sent and latest:
                        sent = latest
                        await page.send_json(latest[0])
                        await page.send_bytes(latest[1])
                    await asyncio.sleep(0.02)

        preview.watching += 1
        watchers.add(page)
        sender = asyncio.create_task(send())
        try:
            async for _ in page:
                pass
        finally:
            sender.cancel()
            watchers.discard(page)
            preview.watching -= 1
        return page

    async def lifetime(app):
        tasks = [asyncio.create_task(broadcast()), asyncio.create_task(redraw())]
        yield
        for task in tasks:
            task.cancel()
        pages.clear()
        await settle()

    async def close_pages(app):
        for page in [*pages, *watchers]:
            await page.close()

    app = web.Application(middlewares=[own_page_only])
    app.add_routes([web.get("/", index), web.get("/live", live), web.get("/camera", camera)])
    app.cleanup_ctx.append(lifetime)
    app.on_shutdown.append(close_pages)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera", type=int, help="camera number, if not the built-in one")
    parser.add_argument("--mains", type=int, choices=(50, 60), default=60, help="mains frequency where you are")
    parser.add_argument("--cell", type=float, default=5, help="cube size in mm")
    parser.add_argument("--offset", type=float, nargs=2, metavar=("DX", "DY"),
                        help="the chip's place from the screen's centre in mm, right and up as you look at the screen")
    options = parser.parse_args()
    scanner = Scanner(HERE / "calibration.json", tracking.board(*BOARD_MM), options.cell, options.mains)
    if options.offset:
        scanner.set_offset(options.offset)
    preview, phone = Preview(), lab.load()
    session = Session(scanner, preview, options.camera, phone)
    web.run_app(make_app(scanner, session, preview, HERE / "scans", body=phone.body_mm), host="127.0.0.1", port=PORT,
                print=lambda *_: print(f"http://localhost:{PORT}", flush=True))


if __name__ == "__main__":
    os.umask(0o077)
    main()
