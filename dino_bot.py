#!/usr/bin/env python3
"""Play Chrome's Dino game on the phone. Open chrome://dino in Chrome first, in portrait."""

import argparse
import sys
import time
from dataclasses import dataclass, replace

import numpy as np

from live import DOWN, UP, LiveLink
from phone import Phone, PhoneError, touch_target

BROWSER = "com.android.chrome"
BROWSER_WINDOW = f"{BROWSER}/org.chromium.chrome.browser.ChromeTabbedActivity"
MAX_CHECK_AGE = 0.3
MAX_UNSEEN, MAX_STALL = 1.5, 0.25

# Screen positions, in pixels, of the game as Chrome lays it out on this phone.
BAND_TOP, BAND_BOTTOM = 965, 1195
GROUND_ROW = 1214
ZONE_LEFT, RIGHT_EDGE = 262, 1060
DINO_LEFT, DINO_RIGHT = 79, 201
HEAD = slice(1104, 1112), slice(152, 198)
FEET = slice(1222, 1232), slice(95, 155)
DUCKED_BODY = slice(1176, 1186), slice(105, 228)
BUTTON_EDGES = (slice(1050, 1058), slice(505, 590)), (slice(1122, 1132), slice(505, 590))
CLEARS_STANDING_DINO = 1100
JOIN_GAP = 24

JUMP_AT, RESTART_AT, START_AT = (540, 1500), (546, 1090), (175, 610)
DOWN_KEY = 20

# Measured over the live link: a tap shows in the video this much later, then the jump follows a fixed curve.
LATENCY = 0.065
RISE_TIME, JUMP_HEIGHT = 0.262, 270
DROP_TIME, MAX_DROP_HOLD = 0.16, 0.5
# The jump peaks well above any cactus, so the fall can start before the cactus is quite behind.
DROP_EARLY = 0.05

# Pixels per second. The game gains 0.001 of its own units per frame, up to 13, and a unit is 3.04 pixels.
START_SPEED, ACCELERATION, TOP_SPEED = 1035, 10.9, 2371


@dataclass
class Obstacle:
    left: float
    right: float
    top: float
    bottom: float

    @property
    def blocks_path(self):
        return self.bottom > CLEARS_STANDING_DINO


@dataclass
class View:
    over: bool
    grounded: bool | None  # None while the colours are changing and nothing stands out, as for obstacles.
    obstacles: list | None
    ducking: bool = False


def read(image):
    """What one video frame shows, or None if it is not the game."""
    gray = np.asarray(image.crop((0, 0, 1080, 1300)).convert("L")).astype(np.int16)
    background = int(np.median(gray[BAND_TOP:BAND_BOTTOM, ZONE_LEFT:RIGHT_EDGE]))
    below = gray[1260:1300, ZONE_LEFT:RIGHT_EDGE]
    line = int(np.median(gray[GROUND_ROW, ZONE_LEFT:RIGHT_EDGE]))
    contrast = abs(line - background)
    if contrast < 24:
        red, green, blue = image.getpixel((540, 1280))
        changing = 85 < background < 215 and max(red, green, blue) - min(red, green, blue) < 16
        return View(False, None, None) if changing else None
    if np.median(np.abs(below - background)) > contrast / 4:
        return None

    # Sprites share the ground line's grey in both themes. Outlines, clouds, stars and the moon do not.
    solid = np.abs(gray - line) < contrast * 0.3
    if all(solid[edge].mean() > 0.9 for edge in BUTTON_EDGES):
        return View(True, False, [])
    standing = bool(solid[HEAD].mean() > 0.7)
    feet_down = bool(solid[FEET].sum() >= 60)
    ducking = feet_down and not standing and bool(solid[DUCKED_BODY].mean() > 0.85)
    return View(False, standing and feet_down, _obstacles(solid[BAND_TOP:BAND_BOTTOM, ZONE_LEFT:RIGHT_EDGE]), ducking)


def _obstacles(solid):
    columns = np.flatnonzero(solid.sum(0) >= 4)
    if not len(columns):
        return []
    found = []
    for run in np.split(columns, np.flatnonzero(np.diff(columns) > JOIN_GAP) + 1):
        rows = np.flatnonzero(solid[:, run[0]:run[-1] + 1].any(1))
        if len(run) >= 12 and len(rows) >= 20:
            found.append(Obstacle(ZONE_LEFT + int(run[0]), ZONE_LEFT + int(run[-1]) + 1,
                                  BAND_TOP + int(rows[0]), BAND_TOP + int(rows[-1]) + 1))
    return found


@dataclass
class Track:
    obstacle: Obstacle
    history: list  # (time, left edge)
    measured: bool = False

    def place(self, now, speed):
        # Wi-Fi only ever makes a frame late, so the one that puts the obstacle closest is the most current.
        left = min(left - speed * (now - seen) for seen, left in self.history[-10:])
        return left, left + self.obstacle.right - self.obstacle.left


class Pilot:
    """Decides when to jump. All times are when things show in the video, so delays are already counted."""

    def __init__(self, speed=START_SPEED):
        self.speed = speed
        self._now = None
        self._tracks = []
        self._jumped = self._dropped = -10.0
        self._holding = False

    def decide(self, now, view):
        """Actions to send after seeing `view` at time `now`."""
        self.speed = min(TOP_SPEED, self.speed + ACCELERATION * (now - (self._now or now)))
        self._now = now
        if view.obstacles is not None:
            self._follow(now, view.obstacles)
            if not (view.grounded or view.ducking) and not self._holding and now - self._jumped > LATENCY + 2 * RISE_TIME + 0.15:
                # In the air without having been told to jump, so take it from here.
                self._jumped = now - LATENCY
        ahead = sorted((*track.place(now, self.speed), track.obstacle) for track in self._tracks)
        actions = []
        landed = view.grounded or view.ducking
        # Letting go early makes the rest of the fall slow, and the link can delay the fall, so wait to see it land.
        held = now - self._dropped
        limit = DROP_TIME + LATENCY if view.grounded is None else MAX_DROP_HOLD
        if self._holding and (landed and held > LATENCY or held > limit):
            self._holding = False
            actions.append("release")

        since = now - self._jumped
        flying = LATENCY / 2 < since < LATENCY + 2 * RISE_TIME and self._dropped < self._jumped
        if flying:
            if since > LATENCY + RISE_TIME / 2 and self._can_land(ahead):
                self._dropped, self._holding = now, True
                actions.append("drop")
        elif not self._holding and since > 2 * LATENCY and (landed or view.grounded is None):
            if self._should_jump(ahead):
                self._jumped = now
                actions.append("jump")
        return actions

    def _should_jump(self, ahead):
        for left, right, obstacle in ahead:
            if obstacle.blocks_path and right > DINO_LEFT:
                # The top of the jump belongs over the middle of the obstacle. One still sliding into view
                # has an unknown middle, so wait for the rest of it.
                until_middle = ((left + right) / 2 - (DINO_LEFT + DINO_RIGHT) / 2) / self.speed
                return until_middle <= LATENCY + RISE_TIME
        return False

    def _can_land(self, ahead):
        """True once everything jumped over is behind the dino and the next thing is far enough away."""
        for left, right, obstacle in ahead:
            if not obstacle.blocks_path:
                continue
            passed = (right - DINO_LEFT) / self.speed <= LATENCY + DROP_EARLY
            arrives = (left - DINO_RIGHT) / self.speed
            if not passed and arrives < LATENCY + DROP_TIME:
                return False
        return True

    def _follow(self, now, obstacles):
        kept = []
        for obstacle in obstacles:
            clipped = obstacle.left <= ZONE_LEFT + 1
            match = None
            for track in self._tracks:
                left, right = track.place(now, self.speed)
                gap = abs(right - obstacle.right) if clipped else abs(left - obstacle.left)
                if gap < 120 and (match is None or gap < match[0]):
                    match = gap, track
            if match is None:
                kept.append(Track(obstacle, [(now, obstacle.left)]))
                continue
            track = match[1]
            self._tracks.remove(track)
            kept.append(track)
            if clipped:
                self._measure(track)
                continue
            known = track.obstacle
            entering = known.right >= RIGHT_EDGE - 4
            width = obstacle.right - obstacle.left if entering else known.right - known.left
            # A bird's wings move, so remember the most it has taken up.
            track.obstacle = Obstacle(obstacle.left, obstacle.left + width, min(known.top, obstacle.top),
                                      max(known.bottom, obstacle.bottom))
            track.history.append((now, obstacle.left))
        for track in self._tracks:
            left, right = track.place(now, self.speed)
            if right > -100 and left < ZONE_LEFT + 60:
                self._measure(track)
                kept.append(track)
        self._tracks = kept

    def _measure(self, track):
        """Nudge the speed once per obstacle. Single frames arrive too unevenly to trust."""
        if track.measured or len(track.history) < 10:
            return
        track.measured = True
        times, places = np.array(track.history).T
        error = -np.polyfit(times - times[0], places, 1)[0] - self.speed
        self.speed += 0.15 * float(np.clip(error, -0.1 * self.speed, 0.1 * self.speed))


class DinoPhone(Phone):
    """A phone that presses only while Chrome is what would receive it."""

    link = None

    def shell(self, command):
        return self.link.shell(command) if self.link else super().shell(command)

    def press(self, action):
        self._guard(BROWSER)
        spot = {"restart": RESTART_AT, "start": START_AT}.get(action, JUMP_AT)
        target = touch_target(self.link.windows(MAX_CHECK_AGE), *spot)
        if target != BROWSER_WINDOW:
            raise PhoneError(f"Stopped: {target or 'something unknown'} is in front, not the game.")
        if action in ("drop", "release"):
            self.link.key(DOWN if action == "drop" else UP, DOWN_KEY)
        else:
            self.link.tap_all([spot])

    def check_address(self):
        """Chrome can be showing any page, so make sure it is the game before the first tap."""
        address = next((node["text"] for node in self._read_nodes() if node["id"] == "url_bar"), None)
        if address is None or address.rstrip("/") not in ("chrome://dino", "dino"):
            raise PhoneError("Open chrome://dino in Chrome on the phone first.")


def play(phone, seconds=None, watch=lambda now, image, view, actions: None):
    """Play until the dino crashes, or for `seconds`. Returns how long the run lasted."""
    pilot, number, view = Pilot(), 0, None
    started = recognised = time.monotonic()
    while True:
        before = number
        number, image = phone.link.next_frame(number, timeout=0.015)
        now = time.monotonic()
        if number != before:
            view = read(image)
            if view:
                recognised = now
        if now - recognised > MAX_UNSEEN:
            raise PhoneError("Stopped: the game is not on screen, or it is paused.")
        if view is None or now - recognised > MAX_STALL:
            continue
        if view.over or seconds and now - started > seconds:
            return now - started
        # Between frames the pilot goes by where everything should be by now.
        actions = pilot.decide(now, view if number != before else replace(view, obstacles=None))
        for action in actions:
            phone.press(action)
        watch(now, image, view, actions)


def begin(phone):
    phone.check_address()
    _, image = phone.link.next_frame(0, timeout=5)
    view = read(image)
    if view and not view.over:
        return
    phone.press("restart" if view else "start")
    number, deadline = 0, time.monotonic() + 5
    while time.monotonic() < deadline:
        number, image = phone.link.next_frame(number, timeout=0.2)
        view = read(image)
        if view and not view.over:
            return
    raise PhoneError("The game did not start.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=1, help="how many games to play")
    args = parser.parse_args()
    try:
        phone = DinoPhone()
        with LiveLink(phone.serial) as phone.link:
            for run in range(1, args.runs + 1):
                begin(phone)
                print(f"Run {run}: crashed after {play(phone):.0f}s.", flush=True)
                time.sleep(1.5)
    except PhoneError as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
