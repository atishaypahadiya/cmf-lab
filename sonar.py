#!/usr/bin/env python3
"""Control the Mac by moving a hand near the phone, using a tone too high to hear and its Doppler shift.

The phone plays the tone, listens for its echo and sends only the narrow band around it, never audio.
"""

import argparse
import asyncio
import contextlib
import hmac
import json
import re
import secrets
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

import macropad
from phone import PhoneError


def volume(change):
    return macropad.command("osascript", "-e", "set volume output volume "
                            f"((output volume of (get volume settings)) + {change})")


# What each gesture does once armed: (name shown on the phone, action), or None for nothing. Edit freely.
ACTIONS = {
    "WAVE": None,  # Reaching past the phone looks the same.
    "DOUBLE_WAVE": macropad.ACTIONS["mute"],
    "PUSH": ("Volume down", volume(-8)),
    "PULL": ("Volume up", volume(+8)),
    "RETREAT": ("Sleep display", macropad.command("pmset", "displaysleepnow")),
}


@dataclass(frozen=True)
class Sensitivity:
    """What the strongest part of a stroke must reach. Room noise seldom gets there, a hand over the phone does."""
    rise: float       # dB above that sideband's usual level.
    dominance: float  # dB above the other sideband. Typing and knocks raise both together.
    echo: float       # dB, absolute, so turning the phone down also shortens its reach.
    spread: float     # Hz of the sideband that is moving.


SENSITIVITY = {
    "low": Sensitivity(rise=10, dominance=8, echo=-75, spread=45),
    "med": Sensitivity(rise=9, dominance=8, echo=-77, spread=45),
    "high": Sensitivity(rise=8, dominance=7, echo=-82, spread=45),
}
# The rest of a stroke only has to reach this, or slow ones would be cut short.
EDGE_RISE, EDGE_DOMINANCE, EDGE_ECHO = 5.0, 6.0, -8.0

# Tuning. Times are in seconds.
STILL_DB = 2.5           # Below this nothing is moving, so the usual level is learned quickly.
PEAK_FRAMES = 3
WAVE_WITHIN = 0.45       # Towards, then away, starting within this.
DOUBLE_WITHIN = 0.9      # Both waves of a double. A single wave waits this long to be sure it is single.
SUSTAINED = 0.3          # Shortest push or pull.
RETREAT_AFTER = 1.0      # Shortest walk away.
RETREAT_WIDTH_HZ = 80    # A whole body smears the echo wider than a hand.
RETREAT_IDLE = 5.0       # And the Mac must have been untouched for this long.
COOLDOWN = 0.6
RETURN_WITHIN = 2.5      # The hand going back after a push or pull is not a gesture.
SETTLE = 0.12            # Stillness needed after a gesture before the next one counts.
BRIDGE = 0.1             # Gaps shorter than this do not end a movement.

CANDIDATES = (18500, 19000, 19500, 20000, 20500)
DEFAULT_HZ = 19500
STRONG_SNR, WEAK_SNR, NEAR_BEST = 30, 15, 8
SWEEP_SKIP, SWEEP_TIME = 0.2, 0.7
STEADY_FOR, STEADY_DB = 0.7, 6.0    # How long a newly heard tone must hold its level before gestures count.

PORT = 8788
PAGE = Path(__file__).resolve().parent / "sonar.html"
BIN_HZ = 48000 / 4096
HALF = 34
BINS = 2 * HALF + 1
OFFSETS = np.arange(-HALF, HALF + 1) * BIN_HZ
UPPER = (OFFSETS >= 25) & (OFFSETS <= 300)
LOWER = (OFFSETS <= -25) & (OFFSETS >= -300)
FLOOR = np.abs(OFFSETS) > 100


def on_bin(hz):
    """The nearest frequency that falls exactly on an FFT bin, which keeps the two sidebands symmetrical."""
    return round(hz / BIN_HZ) * BIN_HZ


def tone_and_noise(power):
    return (10 * float(np.log10(power[HALF - 1:HALF + 2].max())), 10 * float(np.log10(np.median(power[FLOOR]))))


def mac_idle_seconds():
    out = subprocess.run(["ioreg", "-c", "IOHIDSystem", "-d", "4", "-r", "-k", "HIDIdleTime"],
                         capture_output=True, text=True, timeout=5).stdout
    found = re.search(r'"HIDIdleTime" = (\d+)', out)
    return int(found[1]) / 1e9 if found else 0.0


@dataclass
class Motion:
    t: float
    up: float
    down: float
    echo: float   # dB of the stronger sideband beyond its usual level.
    width: float  # Hz of it that is moving.


class Doppler:
    """Turns spectra into how strongly things move towards and away from the phone."""

    WARM_UP = 30

    def __init__(self):
        self._usual = None
        self._count = 0

    def feed(self, t, db):
        power = 10 ** (np.asarray(db) / 10)
        self._count += 1
        if self._usual is None:
            self._usual = power.copy()
        if self._count <= self.WARM_UP:
            self._usual += (power - self._usual) / self._count
            return Motion(t, 0.0, 0.0, -200.0, 0.0)
        # Compared bin by bin, so the tone's own bleed, which is always there, cancels out.
        rise = power / self._usual
        up, down = (10 * float(np.log10(rise[side].mean())) for side in (UPPER, LOWER))
        side = UPPER if up > down else LOWER
        echo = 10 * float(np.log10(np.maximum(power - self._usual, 0)[side].sum() + 1e-20))
        width = float((rise[side] > 10).sum()) * BIN_HZ
        # Learn quickly while still. While moving learn slowly, enough to absorb a fan but not a gesture.
        self._usual += (0.03 if max(up, down) < STILL_DB else 0.002) * (power - self._usual)
        return Motion(t, up, down, echo, width)


@dataclass
class Stroke:
    start: float
    last: float
    peak: int = 0  # Frames that passed the full test.
    width: float = 0.0
    idle: bool | None = None

    @property
    def real(self):
        return self.peak >= PEAK_FRAMES

    @property
    def lasted(self):
        return self.last - self.start


class Recognizer:
    """Turns motion into gestures. `idle` says how many seconds ago the Mac was last touched."""

    def __init__(self, idle=mac_idle_seconds, sensitivity=SENSITIVITY["low"]):
        self._idle, self._need = idle, sensitivity
        self._resting_until = self._quiet_from = None
        self._returning = None, 0.0
        self._forget()

    def _forget(self):
        self._towards = self._away = self._first_wave = self._wave_end = None

    def feed(self, motion):
        t, (direction, peak) = motion.t, self._judge(motion)
        if self._resting_until is not None:
            if direction:
                self._quiet_from = None
            elif self._quiet_from is None:
                self._quiet_from = t
            if t < self._resting_until or self._quiet_from is None or t - self._quiet_from < SETTLE:
                return []
            self._resting_until = None

        if direction > 0:
            self._towards = self._extend(self._towards, motion, peak)
        elif direction < 0:
            self._away = self._extend(self._away, motion, peak)
        towards, away = self._towards, self._away

        if (towards and away and towards.real and away.real and towards is not self._wave_end
                and 0 < away.start - towards.start <= WAVE_WITHIN):
            self._wave_end = towards
            if self._first_wave is not None:
                return self._rest(t, "DOUBLE_WAVE")
            self._first_wave = towards.start
        if self._first_wave is not None:
            return self._rest(t, "WAVE") if t - self._first_wave > DOUBLE_WITHIN else []

        # Until now it could still have turned into a wave.
        if towards and towards.real and towards.lasted > SUSTAINED and t - towards.start > WAVE_WITHIN:
            return self._rest(t, "PUSH")
        if away and away.real and away.lasted > SUSTAINED:
            if away.idle is None:
                away.idle = self._idle() > RETREAT_IDLE
            if not away.idle or away.width < RETREAT_WIDTH_HZ:
                return self._rest(t, "PULL")
            if away.lasted > RETREAT_AFTER:
                return self._rest(t, "RETREAT")
            if t - away.last > BRIDGE:
                return self._rest(t, "PULL")
        return []

    def _judge(self, motion):
        """(direction, whether this frame passes the full test)."""
        rise, lead, need = max(motion.up, motion.down), abs(motion.up - motion.down), self._need
        if rise < EDGE_RISE or lead < EDGE_DOMINANCE or motion.echo < need.echo + EDGE_ECHO:
            return 0, False
        return (1 if motion.up > motion.down else -1), (
            rise >= need.rise and lead >= need.dominance and motion.echo >= need.echo and motion.width >= need.spread)

    @staticmethod
    def _extend(stroke, motion, peak):
        if stroke is None or motion.t - stroke.last > BRIDGE:
            stroke = Stroke(motion.t, motion.t)
        stroke.last, stroke.peak, stroke.width = motion.t, stroke.peak + peak, max(stroke.width, motion.width)
        return stroke

    def _rest(self, t, name):
        self._forget()
        self._resting_until, self._quiet_from = t + COOLDOWN, None
        unwanted, until = self._returning
        if name == unwanted and t < until:
            return []
        self._returning = {"PUSH": "PULL", "PULL": "PUSH"}.get(name), t + RETURN_WITHIN
        return [name]


def choose(rows):
    """The highest frequency that comes through strongly, or None if nothing does."""
    best = max(row["snr"] for row in rows)
    if best < WEAK_SNR:
        return None
    strong = [row["hz"] for row in rows if row["snr"] >= max(min(STRONG_SNR, best), best - NEAR_BEST)]
    return max(strong)


class Session:
    """One connected phone. Starts in dry run, whatever the last one was doing."""

    def __init__(self, actions=ACTIONS, idle=mac_idle_seconds, record=None):
        self.armed = False
        self.sensitivity = "low"
        self.hz = on_bin(DEFAULT_HZ)
        self._actions, self._idle, self._record = actions, idle, record
        self._sweep = None
        self._listen_afresh()

    def _recognize_afresh(self):
        self._recognizer = Recognizer(self._idle, SENSITIVITY[self.sensitivity])

    def _listen_afresh(self):
        self._doppler = Doppler()
        self._recognize_afresh()
        self._snr, self._settling = None, None
        self._ready = False

    def state(self):
        return {"type": "state", "armed": self.armed, "hz": self.hz, "calibrating": self._sweep is not None,
                "sensitivity": self.sensitivity}

    def on_text(self, text):
        try:
            message = json.loads(text)
            kind = message["type"]
        except (ValueError, KeyError, TypeError):
            return []
        if kind == "arm":
            self.armed = message.get("on") is True
        elif kind == "sensitivity" and message.get("level") in tuple(SENSITIVITY):
            self.sensitivity = message["level"]
            self._recognize_afresh()
        elif kind == "calibrate":
            self._sweep = {"left": deque(map(on_bin, CANDIDATES)), "since": None, "heard": [], "rows": []}
            self.hz = self._sweep["left"][0]
        else:
            return []
        return [self.state()]

    def on_frame(self, data):
        if len(data) != 8 * (BINS + 2):
            return []
        hz, t, *db = np.frombuffer(data, "<f8")
        db = np.array(db)
        if not np.isfinite([hz, t]).all() or not np.isfinite(db).all() or abs(hz - self.hz) > 1:
            return []
        if self._record:
            self._record.write(data)
        if self._sweep is not None:
            return self._calibrate(t, db)
        if not self._hears_tone(t, db):
            return []
        return [{"type": "gesture", "name": name, "action": self._actions[name] and self._actions[name][0],
                 "fired": self.armed and self._actions[name] is not None}
                for name in self._recognizer.feed(self._doppler.feed(t, db))]

    def _hears_tone(self, t, db):
        """Without a steady tone there is no echo to trust, and any noise in the room looks like a hand."""
        tone, noise = tone_and_noise(10 ** (db / 10))
        self._snr = tone - noise if self._snr is None else self._snr + 0.05 * (tone - noise - self._snr)
        if self._snr < WEAK_SNR:
            self._ready, self._settling = False, None
        elif not self._ready:
            # The hand raising the volume moves too, and each step of the volume looks like motion.
            if self._settling is None or abs(tone - self._settling[1]) > STEADY_DB:
                self._settling = t, tone
            elif t - self._settling[0] >= STEADY_FOR:
                self._doppler = Doppler()
                self._recognize_afresh()
                self._ready = True
        return self._ready

    def act(self, name):
        self._actions[name][1]()

    def _calibrate(self, t, db):
        sweep = self._sweep
        sweep["since"] = t if sweep["since"] is None else sweep["since"]
        if t - sweep["since"] < SWEEP_SKIP:
            return []
        sweep["heard"].append(db)
        if t - sweep["since"] < SWEEP_TIME:
            return []
        power = (10 ** (np.array(sweep["heard"]) / 10)).mean(0)
        level, floor = tone_and_noise(power)
        sweep["rows"].append({"hz": sweep["left"].popleft(), "level": level, "floor": floor, "snr": level - floor})
        sweep["since"], sweep["heard"] = None, []
        if sweep["left"]:
            self.hz = sweep["left"][0]
            return [self.state()]
        chosen = choose(sweep["rows"])
        self.hz = chosen or on_bin(DEFAULT_HZ)
        self._sweep = None
        self._listen_afresh()
        return [{"type": "calibration", "rows": sweep["rows"], "hz": self.hz, "heard": chosen is not None}, self.state()]


def report(reply):
    if reply["type"] == "gesture":
        result = (reply["action"] + ("" if reply["fired"] else "  (dry run)")) if reply["action"] else "no action"
        print(f"{time.strftime('%H:%M:%S')}  {reply['name']:11}  {result}", flush=True)
    elif reply["type"] == "calibration":
        print("Frequency   Tone     Noise    SNR")
        for row in reply["rows"]:
            print(f"{row['hz']:7.0f} Hz {row['level']:5.0f} dB {row['floor']:5.0f} dB {row['snr']:4.0f} dB")
        print(f"Using {reply['hz']:.0f} Hz." if reply["heard"]
              else "The tone was not heard. Turn up the phone's media volume and calibrate again.", flush=True)


def make_app(token, actions=ACTIONS, record=None):
    page = PAGE.read_text()
    origins = {f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"}
    current = None

    async def index(_):
        return web.Response(text=page, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def act(session, name):
        try:
            await asyncio.to_thread(session.act, name)
        except Exception as error:
            print(f"{name} failed: {error}", file=sys.stderr, flush=True)

    async def connect(request):
        nonlocal current
        # Browsers cannot set headers on a socket, so the token travels as its second protocol name.
        offered = [part.strip() for part in request.headers.get("Sec-WebSocket-Protocol", "").split(",")]
        given = offered[1] if len(offered) == 2 and offered[0] == "sonar" else ""
        if request.headers.get("Origin") not in origins or not hmac.compare_digest(given.encode(), token.encode()):
            raise web.HTTPForbidden()
        socket = web.WebSocketResponse(protocols=("sonar",), heartbeat=10, max_msg_size=4096)
        await socket.prepare(request)
        if current is not None and not current.closed:
            await current.close()
        current = socket
        session, running = Session(actions, record=record), set()
        print("Phone connected, in dry run.", flush=True)
        await socket.send_json(session.state())
        async for message in socket:
            if message.type == WSMsgType.TEXT:
                replies = session.on_text(message.data)
            elif message.type == WSMsgType.BINARY:
                replies = session.on_frame(message.data)
            else:
                continue
            for reply in replies:
                report(reply)
                if reply["type"] == "gesture" and reply["fired"]:
                    task = asyncio.create_task(act(session, reply["name"]))
                    running.add(task)
                    task.add_done_callback(running.discard)
                with contextlib.suppress(ConnectionError):
                    await socket.send_json(reply)
        print("Phone disconnected.", flush=True)
        return socket

    app = web.Application()
    app.add_routes([web.get("/", index), web.get("/ws", connect)])
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", action="store_true", help="walking away locks the Mac instead of sleeping the display")
    parser.add_argument("--record", metavar="FILE", help="save the narrow band the phone sends, for tuning")
    args = parser.parse_args()
    actions = ACTIONS | ({"RETREAT": macropad.ACTIONS["lock"]} if args.lock else {})
    token = secrets.token_urlsafe(16)

    def opened(phone):
        macropad.open_pad(phone, f"http://localhost:{PORT}/#{token}", tab="cmf-sonar")
        print("Sonar is open on the phone. Tap Calibrate there. Ctrl-C stops it.", flush=True)

    stop = threading.Event()
    threading.Thread(target=macropad.keep_connected, daemon=True,
                     args=(lambda: macropad.connect_phone(PORT), opened, stop)).start()
    with open(args.record, "ab") if args.record else contextlib.nullcontext() as record:
        web.run_app(make_app(token, actions, record), host="127.0.0.1", port=PORT, print=None)
    stop.set()
    with contextlib.suppress(PhoneError):
        macropad.close_tunnel(PORT)


if __name__ == "__main__":
    main()
