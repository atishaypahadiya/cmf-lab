"""A made-up magnet scanned by a made-up phone. Everything after the senses is the real scanner."""

import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np
from aiohttp import web
from scipy.spatial.transform import Rotation

LAB = Path(__file__).resolve().parent.parent.parent
sys.path[:0] = [str(LAB), str(LAB / "mag-scan")]

import field
import mag_scan
import tracking
from tomograph import Scanner

EARTH, BIAS = np.array([6.0, -41.0, 22.0]), np.array([-120.0, -80.0, -150.0])
MAGNET, MOMENT = np.array([0.0, 30.0, 372.0]), np.array([1.49e6, 0.42e6, 0.28e6])
CHIP = np.array([21.0, 57.0, field.CHIP_DEPTH_MM])
FACING = Rotation.from_euler("y", 180, degrees=True)
AHEAD = Rotation.from_euler("y", 50, degrees=True) * Rotation.from_euler("x", -90, degrees=True)
LAG, SWEEP, FRAME = 0.06, 124.0, 1 / 15
# Height above the magnet, rows, width and depth of each pass, in mm.
PASSES, ROWS, WIDE, TALL, CELL = (15, 29, 43), 8, 170, 126, 7


def sweep(u):
    """(turn, place) of the phone, with its magnetometer gliding over the magnet in rows, then again higher."""
    layer, part = divmod(min(u, 0.99999) * len(PASSES), 1)
    layer, down = int(layer), part if int(layer) % 2 == 0 else 1 - part
    here, after = PASSES[layer], PASSES[min(layer + 1, len(PASSES) - 1)]
    height = here + (after - here) * max(0, (part - 0.94) / 0.06)
    chip = MAGNET + (WIDE / 2 * math.sin(math.pi * (ROWS * (layer + part) - 0.5)), TALL * (0.5 - down), height)
    lean = Rotation.from_euler("xyz", (14 + 3 * math.sin(9 * u), 4 * math.cos(7 * u), 2 * math.sin(5 * u)), degrees=True)
    turn = FACING * lean
    return turn, chip - turn.as_matrix() @ CHIP


def rest(u):
    """Still, and far enough from the magnet to learn what the room alone reads."""
    return FACING * Rotation.from_euler("x", 14, degrees=True), np.array([-260.0, 60.0, 700.0])


def leave(u):
    """Aside, so that the phone does not stand in front of what it found."""
    turn, place = sweep(1)
    return turn, place + np.array([-85.0, 62.0, 10.0]) * (u * u * (3 - 2 * u))


def back(u):
    (turn, start), (_, end) = leave(1), sweep(0)
    return turn, start + (end - start) * (u * u * (3 - 2 * u))


def arrive(u):
    ease = u * u * (3 - 2 * u)
    (from_turn, start), (to_turn, end) = rest(1), sweep(0)
    turn = from_turn * Rotation.from_rotvec((from_turn.inv() * to_turn).as_rotvec() * ease)
    return turn, start + (end - start) * ease


class Lens:
    """Draws what the webcam would see: the phone's lit screen in a dark, empty room."""

    def __init__(self, focal):
        self._focal = focal
        cell, tags = 20, cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_25h9)
        self._screen = np.zeros((20 * cell, 9 * cell), np.float32)
        self._screen[cell:-cell] = 0.7
        for name in (0, 1):
            top = 2 * cell + 9 * cell * name
            self._screen[top:top + 7 * cell, cell:-cell] = cv2.aruco.generateImageMarker(tags, name, 7 * cell) / 255 * 0.7
        mm = mag_scan.BOARD_MM[0] / 7
        across, up = 4.5 * mm, 10 * mm
        self._edges = np.array([[-across, up, 0], [across, up, 0], [across, -up, 0], [-across, -up, 0]])
        self._flat = np.float32([[0, 0], [9 * cell, 0], [9 * cell, 20 * cell], [0, 20 * cell]]) - 0.5

    def see(self, turn, place):
        height, width = tracking.PICTURE
        points = (self._edges @ turn.T + place) @ tracking.WORLD_FROM_CAMERA
        pixels = points[:, :2] / points[:, 2:] * self._focal + (width / 2, height / 2)
        warp = cv2.getPerspectiveTransform(self._flat, pixels.astype(np.float32))
        shown = cv2.warpPerspective(self._screen, warp, (width, height), flags=cv2.INTER_AREA, borderValue=0.004)
        shown = cv2.GaussianBlur(shown, (0, 0), 0.8) ** (1 / 2.2)
        return (shown * 255).astype(np.uint8)


class Desk:
    """Time, the phone and the webcam. `play` moves them all on, and the scanner only hears what they would say."""

    def __init__(self, folder):
        saved = folder / "calibration.json"
        saved.write_text(json.dumps({"bias": BIAS.tolist(), "offset": CHIP[:2].tolist(), "lag": LAG,
                                     "focal": tracking.TYPICAL_FOCAL}))
        self.scanner = Scanner(saved, tracking.board(*mag_scan.BOARD_MM), CELL)
        self.scanner.connected({"tag_mm": mag_scan.BOARD_MM[0], "apart_mm": mag_scan.BOARD_MM[1]})
        self.preview, self.now = mag_scan.Preview(), 100.0
        self.preview.watching, self.preview.SPACING = 1, 0
        self._finder, self._lens = tracking.Finder(), Lens(self.scanner.focal(tracking.PICTURE))
        self._random, self._waiting, self._frame, self._recent = np.random.default_rng(1), [], 0.0, []

    def play(self, path, start, end, seconds):
        """Go from `start` to `end` along the path, as shares of it, in that many seconds."""
        began = self.now
        while self.now < began + seconds - 1e-9:
            self.now += 0.005
            turn, place = path(start + (end - start) * min(1, (self.now - began) / seconds))
            matrix = turn.as_matrix()
            self.scanner.turn(self.now, (AHEAD.inv() * turn).as_quat())
            if round(self.now / 0.005) % 4 == 0:
                anomaly = field.dipole(place + matrix @ CHIP - MAGNET, MOMENT)
                reading = matrix.T @ (EARTH + anomaly) + BIAS + self._random.normal(0, 0.2, 3)
                self._recent = [*self._recent[-7:], reading]
                self.scanner.reading(self.now, np.mean(self._recent, axis=0))
            if self.now >= self._frame:
                self._frame = self.now + FRAME
                self._waiting.append((self.now + LAG, matrix, place))
            while self._waiting and self._waiting[0][0] <= self.now:
                arrived, *pose = self._waiting.pop(0)
                grey = self._lens.see(*pose)
                tags = self._finder.find(grey)
                self.preview.offer(grey, tags, self.scanner.sight(arrived, tags, grey.shape), arrived)


class Nobody:
    trouble, screen = "", 0.4


class Page:
    """Serves the real dashboard, and sends it a moment of the scan when told to."""

    def __init__(self, desk):
        self._desk, self._live, self._camera, self._drawn = desk, None, None, None

    def app(self):
        app = web.Application()
        app.add_routes([web.get("/", self._index), web.get("/live", self._join), web.get("/camera", self._watch)])
        return app

    async def _index(self, request):
        return web.FileResponse(LAB / "mag-scan/dashboard.html")

    async def _open(self, request, name):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        setattr(self, name, socket)
        async for sent in socket:
            if sent.data in mag_scan.KEYS:
                self._desk.scanner.command(sent.data)
        return socket

    async def _join(self, request):
        return await self._open(request, "_live")

    async def _watch(self, request):
        return await self._open(request, "_camera")

    @property
    def ready(self):
        return self._live is not None and self._camera is not None

    async def send(self, everything=False):
        """Returns how many messages went out."""
        desk = self._desk
        message = mag_scan.snapshot(desk.scanner, Nobody, desk.now, (77, 164), everything)
        if everything or desk.scanner.scanned() != self._drawn:
            self._drawn = desk.scanner.scanned()
            message["picture"] = desk.scanner.picture()
        await self._live.send_json(message)
        if not desk.preview.latest:
            return 1
        about, picture = desk.preview.latest
        await self._camera.send_json(about)
        await self._camera.send_bytes(picture)
        return 3
