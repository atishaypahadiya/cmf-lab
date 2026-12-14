"""Turns a stream of readings, orientations and camera views into a map of what is magnetic."""

import contextlib
import json
import math
import threading
from collections import deque
from datetime import datetime

import numpy as np

import field
import flux
import tracking
from tumble import Tumble

HOLD = 2.0
# This phone averages its compass over about 0.16 s, so a reading describes a moment this long before it.
COMPASS_LATE = 0.08
# A leap of more mm than this between two pictures is a misread tag, unless the next picture agrees. A hand waving
# the phone moves it half as far. After missed pictures it may have gone further, by this many mm a second.
LEAP, HURRY, FRAME = 80, 800, 1 / 30
# How long the tags may be hidden before the phone's path in between is anyone's guess.
BLINK = 0.25
# After a magnet is met, when to try to work out where the chip is. The last try reports why it failed.
MAGNET_TRIES = (5.0, 8.0, 11.0, 15.0)


class Scanner:
    """All times are the Mac's, in seconds. Camera times are when a picture arrived."""

    def __init__(self, saved, board, cell_mm=5, mains=60):
        self._saved, self._board, self.mains = saved, board, mains
        known = json.loads(saved.read_text()) if saved.exists() else {}
        self.bias = np.array(known["bias"]) if "bias" in known else None
        self.offset = np.array(known.get("offset", (0.0, 0.0)))
        self.lag = known.get("lag", 0.05)
        # As a share of the picture's width, so that it holds at any resolution.
        self._focal = known.get("focal", tracking.TYPICAL_FOCAL)
        self.grid, self.earth, self.phone = field.Grid(cell_mm), None, {}
        self._rough = None
        self.phase, self.paused, self.note = "idle", False, ""
        # Views of the tag, kept to work out the lens and the camera's delay whenever there are enough.
        self._views = deque(maxlen=900)
        self._lock = threading.RLock()
        self._begin("idle")
        self.connected({})

    def focal(self, shape):
        return self._focal * tracking.full_width(shape)

    def connected(self, phone):
        """The phone's idea of "ahead" starts afresh with every connection."""
        with self._lock:
            self.phone = phone
            if "apart_mm" in phone:
                self._board = tracking.board(phone["tag_mm"], phone["apart_mm"])
            self._turns, self._links, self._world = tracking.Turns(), deque(maxlen=150), None
            self._sights, self._waiting = deque(maxlen=60), deque(maxlen=100)
            self._hum, self._level, self._route = field.Hum(self.mains), None, deque(maxlen=150)
            self._beats, self._astray, self._doubtful = deque(maxlen=100), 0, float("-inf")
            self._leapt = None
            self._views.clear()
            if self.phase in ("tumble", "hold", "magnet"):
                self._begin(self.phase)

    def _begin(self, phase, note=""):
        self.phase, self.note = phase, note
        self._gathered, self._started, self._tries = [], None, list(MAGNET_TRIES)
        self._tumble, self._dumped = Tumble() if phase == "tumble" else None, float("-inf")

    def set_offset(self, offset):
        self.offset = np.array(offset, float)
        self._save()

    def command(self, name):
        with self._lock:
            if name == "calibrate":
                self._begin("tumble")
            elif name == "tare":
                self._hold(quick=True)
            elif name == "cancel":
                if self.phase in ("tumble", "hold", "magnet"):
                    self._begin("idle" if self.earth is None else "scan")
            elif name == "clear":
                self.grid.clear()
            elif name == "pause":
                self.paused = not self.paused
            elif name == "magnet":
                if self.earth is None:
                    self.note = "Zero first with T or Z"
                else:
                    self._begin("magnet", "Glide past a fixed magnet, turn the phone a quarter turn, glide past again")

    def _hold(self, quick=False):
        if not self.grid.samples:
            # A better idea of the lens would move everything already on the map, so only learn it before there is any.
            with contextlib.suppress(field.Unclear):
                self._learn_camera()
        # The gyroscope may have drifted on the walk back, so let only fresh views say which way is ahead.
        self._links.clear()
        self._begin("hold")
        self._quick = quick

    # What arrives

    def turn(self, time, quaternion):
        with self._lock:
            self._turns.add(time, quaternion)

    def reading(self, time, raw):
        with self._lock:
            time, raw = time - COMPASS_LATE, np.asarray(raw, float)
            self._beats.append(time)
            self._level = self._hum.add(time, raw)
            self._waiting.append((time, raw, self._level, self._hum.middle() if self._level is not None else None))
            self._settle()

    def sight(self, arrived, tags, shape):
        """One picture, with the corners of each tag in it. Returns the phone's distance in cm."""
        with self._lock:
            if not tags:
                return None
            time = arrived - self.lag
            felt = self._turns.at(time)
            found = tracking.poses(tags, self._board, self.focal(shape), shape)
            distance = float(np.linalg.norm(found[0][1])) / 10
            self._views.append((arrived, tags, shape))
            expected = self._world @ felt if self._world is not None and felt is not None else None
            pose = tracking.choose(found, expected)
            if pose is None:
                self._doubtful = arrived
            elif self._steady(time, pose[1]) and (felt is None or self._link(pose[0], felt)):
                self._sights.append((time, pose[1]))
                self._settle()
            return distance

    def _steady(self, time, place):
        """False for a leap, until a second picture shows that the phone really is there."""
        def follows(sight):
            return np.linalg.norm(place - sight[1]) < LEAP + HURRY * max(0, time - sight[0] - FRAME)
        if self._sights and not follows(self._sights[-1]):
            if self._leapt is None or not follows(self._leapt):
                self._leapt = time, place
                return False
            # Nothing is known about the way from the old place to this one.
            self._sights.clear()
            self._sights.append(self._leapt)
        self._leapt = None
        return True

    def _link(self, seen, felt):
        """Keep track of how the gyroscope's axes lie in the room. False if this view contradicts the others."""
        link = seen @ felt.T
        if self._world is not None and field.angle(link, self._world) > 20:
            self._astray += 1
            if self._astray < 20:
                return False
            self._links.clear()
        self._astray = 0
        # How far the tag leans is hard to see when it squarely faces the camera, so those views count for little.
        lean = 1 - seen[2, 2] ** 2
        self._links.append(link * (0.05 + lean))
        self._world = field.mean_turn(self._links)
        return True

    # What it means

    def _settle(self):
        """Handle the readings whose orientation and place are both known by now."""
        while self._waiting:
            time, raw, level, middle = self._waiting[0]
            if self._turns.latest() < time:
                return
            felt = self._turns.at(time)
            if self.phase == "tumble":
                self._waiting.popleft()
                if felt is not None:
                    self._tumbled(time, felt, raw)
                continue
            if not self._sights or self._sights[-1][0] < time:
                # Pictures arrive last. The queue's own length limits how long this waits.
                return
            self._waiting.popleft()
            place = self._place(time)
            if felt is not None and place is not None and self._world is not None:
                self._located(time, self._world @ felt, place, raw, level, middle)

    def _place(self, time):
        for (start, first), (end, second) in zip(list(self._sights)[-2::-1], list(self._sights)[:0:-1]):
            if start <= time <= end:
                return first + (second - first) * (time - start) / (end - start) if end - start < BLINK else None
        return None

    def _tumbled(self, time, felt, raw):
        self._tumble.add(time, felt, raw)
        if self._tumble.done or time - self._dumped > 2:
            self._dumped = time
            self._tumble.save(self._saved.with_name("last-tumble.npz"))
        if not self._tumble.done:
            return
        self.bias, self._rough, self.earth = self._tumble.bias, None, None
        self.grid.clear()
        self._save(residual=self._tumble.residual)
        self._hold()

    def _learn_camera(self):
        shape = self._views[-1][2] if self._views else (1, 1)
        views = list(self._views)
        focal = tracking.solve_focal([tags for _, tags, _ in views], self._board, shape)
        # Seen through the corrected lens, the leans come out right, and the delay depends on them.
        seen = [(arrived, tracking.choose(tracking.poses(tags, self._board, focal, shape), None))
                for arrived, tags, _ in views[::1 + len(views) // 200]]
        self.lag = tracking.solve_lag([(arrived, pose[0]) for arrived, pose in seen if pose], self._turns)
        self._focal = focal / tracking.full_width(shape)
        self._links.clear()
        self._sights.clear()
        self._world = None
        self._save()

    def _located(self, time, turn, place, raw, level, middle):
        if self.phase == "hold":
            self._held(time, turn, place, raw)
            return
        own = self.bias if self.bias is not None else self._rough
        if own is None or self.earth is None:
            return
        anomaly = turn @ (raw - own) - self.earth
        if self.phase == "magnet":
            self._swept(time, turn, place, anomaly)
        elif self.phase == "scan" and not self.paused:
            chip = place + turn @ (*self.offset, field.CHIP_DEPTH_MM)
            self.grid.add(chip, anomaly)
            self._route.append((time, chip))
            if level is not None:
                then, spot = min(self._route, key=lambda step: abs(step[0] - middle))
                if abs(then - middle) < 0.03:
                    self.grid.add_hum(spot, level)

    def _held(self, time, turn, place, raw):
        found = turn @ (raw - (0 if self.bias is None else self.bias))
        if self._gathered and time - self._gathered[-1][0] > 0.3:
            self._gathered.clear()
        self._gathered.append((time, place, found, raw))
        times, places, fields, raws = zip(*self._gathered)
        if np.ptp(places, axis=0).max() > 12 or np.ptp(fields, axis=0).max() > 8:
            self._gathered.clear()
        elif time - times[0] >= HOLD:
            self._zero(np.mean(fields, axis=0), np.mean(raws, axis=0))

    def _zero(self, earth, raw):
        if self.bias is None:
            # Nothing tells the Earth from the phone yet. The phone's part is larger, so call it all the phone's:
            # that goes less wrong when the phone is tilted.
            self._rough, self.earth = raw, np.zeros(3)
            self._begin("scan", "Rough zero. Keep the phone at the same angle, or press Z to calibrate")
            return
        self.earth, strength = earth, np.linalg.norm(earth)
        self._begin("scan", "" if 20 < strength < 70 else
                    f"This spot reads {strength:.0f} µT and the Earth is 25 to 65. Zero further from metal, or press Z")

    def _swept(self, time, turn, place, anomaly):
        if self._started is None:
            if np.linalg.norm(anomaly) < 20:
                return
            self._started = time
        self._gathered.append((turn, place, anomaly))
        if time - self._started < self._tries[0]:
            return
        self._tries.pop(0)
        try:
            offset, doubt = field.solve_offset(*zip(*self._gathered[::1 + len(self._gathered) // 250]))
        except field.Unclear as unclear:
            if self._tries:
                self.note = str(unclear)
            else:
                self._begin("scan", str(unclear))
            return
        self.offset = np.array(offset)
        self.grid.clear()
        self._save()
        self._begin("scan", f"Chip found {offset[0]:+.0f} mm across and {offset[1]:+.0f} mm up from the screen's centre, "
                            f"give or take {max(1, 2 * doubt):.0f} mm")

    # What leaves

    def _save(self, **more):
        known = {"offset": self.offset.tolist(), "lag": self.lag, "focal": self._focal, **more}
        if self.bias is not None:
            known["bias"] = self.bias.tolist()
        self._saved.write_text(json.dumps(known))

    def rate(self):
        if len(self._beats) < 2:
            return 0.0
        return (len(self._beats) - 1) / (self._beats[-1] - self._beats[0])

    def state(self, now):
        with self._lock:
            locked = bool(self._sights) and now - self._sights[-1][0] < 0.4
            live = bool(self._beats) and now - self._beats[-1] < 0.5
            pose = None
            if locked and self._world is not None and (felt := self._turns.at(self._sights[-1][0])) is not None:
                turn = self._world @ felt
                pose = {"place": self._sights[-1][1].round(1).tolist(), "turn": turn.round(4).ravel().tolist()}
            tumble = self._tumble and self._tumble.state()
            hold = magnet = None
            if self.phase == "hold":
                # Readings wait for their picture, so the newest one is always a little old.
                steady = self._gathered and now - self._gathered[-1][0] < 0.5
                length = self._gathered[-1][0] - self._gathered[0][0] if steady else 0
                hold = {"progress": round(min(1.0, length / HOLD), 3), "quick": self._quick,
                        "why": "Hold still" if locked else "Lean the phone back a little"
                        if now - self._doubtful < 0.4 else "Show the tag to the camera"}
            if self.phase == "magnet":
                magnet = {"progress": round(min(1.0, (now - self._started) / MAGNET_TRIES[-1]), 3) if self._started else 0.0}
            return {"phase": self.phase, "note": self._tumble.note if self._tumble else self.note,
                    "tumble": tumble, "hold": hold, "magnet": magnet, "calibrated": self.bias is not None,
                    "paused": self.paused, "locked": locked, "live": live,
                    "samples": self.grid.samples, "peak": round(float(self.grid.peak()), 1),
                    "hum_peak": round(float(self.grid.hum_peak()), 2),
                    "hum": round(float(self._level), 2) if live and self._level is not None else None,
                    "hz": round(self.rate(), 1) if live else 0, "pose": pose, "offset": self.offset.round(1).tolist(),
                    "cell": self.grid.size, "clears": self.grid.clears, "mains": self.mains}

    def cells(self, everything=False):
        with self._lock:
            return self.grid.rows() if everything else self.grid.changed()

    def scanned(self):
        """Changes whenever the map does."""
        return self.grid.clears, self.grid.samples

    def picture(self):
        with self._lock:
            arrays = self.grid.arrays()
        return flux.picture(arrays, self.grid.size)

    def export(self, folder):
        """Write the scan as JSON and as a point cloud, and return both paths, or None if there is nothing."""
        with self._lock:
            rows = self.grid.rows()
            if not rows:
                self.note = "Nothing scanned yet"
                return None
            folder.mkdir(parents=True, exist_ok=True)
            name = datetime.now().strftime("%Y-%m-%d-%H%M%S")
            saved, cloud = folder / f"{name}.json", folder / f"{name}.ply"
            saved.write_text(json.dumps({
                "axes": "mm from the Mac's camera, seen from the chair: x right, y up, z towards you",
                "cell_mm": self.grid.size, "samples": self.grid.samples, "earth_ut": self.earth.round(3).tolist(),
                "phone_bias_ut": None if self.bias is None else self.bias.round(3).tolist(), "chip_offset_mm": self.offset.tolist(),
                "focal_share": self._focal, "camera_lag_s": self.lag, "rate_hz": round(self.rate(), 3),
                "mains_hz": self.mains, "sensor": self.phone,
                "cells": [dict(zip(("i", "j", "k", "samples", "strength_ut", "bx", "by", "bz", "mains_ut"), row))
                          for row in rows]}))
            peak = math.log1p(max(row[4] for row in rows))
            lines = []
            for row in rows:
                grey = round(255 * math.log1p(row[4]) / peak) if peak else 0
                lines.append(" ".join(map(str, (*self.grid.centre(row[:3]), *row[5:8], row[4],
                                                math.nan if row[8] is None else row[8], *[grey] * 3))))
            names = [f"property float {name}" for name in ("x", "y", "z", "bx", "by", "bz", "strength", "mains")]
            names += [f"property uchar {name}" for name in ("red", "green", "blue")]
            cloud.write_text("\n".join(["ply", "format ascii 1.0", f"element vertex {len(rows)}", *names, "end_header",
                                        *lines]) + "\n")
            self.note = f"Saved {name}.json and .ply"
            return saved, cloud
