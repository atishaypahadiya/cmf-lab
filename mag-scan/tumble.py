"""Step one of calibration: telling the phone's own magnetism from the Earth's while it is turned every way."""

import itertools
from collections import deque

import numpy as np

import field

# Directions the screen can point, as you see them: x to your right, y up, z towards you.
_SIGNS = [*np.vstack([np.eye(3), -np.eye(3)]), *map(np.array, itertools.product((1, -1), repeat=3))]
SECTORS = np.array([signs / np.linalg.norm(signs) for signs in _SIGNS])
NEEDED = 12


def _name(signs):
    words = [word[0] if sign > 0 else word[1] for sign, word in
             zip((signs[1], signs[0], signs[2]), (("up", "down"), ("right", "left"), ("towards you", "away from you"))) if sign]
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


NAMES = [_name(signs) for signs in _SIGNS]


def fit(readings, limit):
    """(phone's own field, RMS error, which readings agree), setting aside up to a fifth as disturbed.

    In one even field the strength is the same whichever way the phone points, once its own part is taken off. So
    the readings lie on a ball around that part, and nothing here depends on the gyroscope, which runs ahead of the
    compass.
    """
    kept = np.ones(len(readings), bool)
    for _ in range(3):
        bias, strength = field.ball(readings[kept])
        misses = np.abs(np.linalg.norm(readings - bias, axis=1) - strength)
        kept = misses < max(limit, 2.5 * np.median(misses))
    if kept.mean() < 0.8:
        kept[:] = True
    return bias, float(np.sqrt((misses[kept] ** 2).mean())), kept


class Tumble:
    """Uses the longest recent stretch that fits one even field, so a start beside the Mac is forgotten."""
    LONGEST, SHORTEST, STEP = 60.0, 4.0, 2.0
    EVEN, PATIENCE, STUCK = 2.5, 45.0, 14.0
    # Beside a Mac the strength can look even when the direction is not, so check that against the gyroscope too.
    # Real even air gave up to 5 and a simulated desk 7 to 9. It means something only once there have been enough
    # sectors, and only for moments when the phone turned little while its compass was averaging.
    DIRECTION, SETTLE, ENOUGH, TURNED, MOMENTS = 7.0, 10.0, 8, 40, 100
    # Readings the phone averages into each one it hands out.
    AVERAGED = 8
    # A quarter of a second of pointing somewhere.
    DWELL = 12

    def __init__(self):
        self._times, self._turns, self._readings, self._sectors, self._smoothed = (deque() for _ in range(5))
        self._recent, self._slow = deque(maxlen=self.AVERAGED), deque()
        # Any few seconds look even by themselves, so beside a Mac it starts over and over without getting anywhere.
        self._hasty, self._going = False, None
        self._view = self._started = None
        self._fitted = float("-inf")
        self._covered = np.zeros(len(SECTORS), bool)
        self._even = True
        self.bias, self.residual, self.limit, self.done = None, None, self.EVEN, False

    def add(self, time, turn, raw):
        if self._view is None:
            self._started = self._going = time
            self._view = self._stand(turn)
        shown = self._view @ turn
        self._times.append(time)
        self._turns.append(turn)
        self._recent.append(turn)
        self._smoothed.append(np.mean(self._recent, axis=0))
        self._slow.append(field.angle(self._recent[0], turn) < self.TURNED)
        self._readings.append(raw)
        self._sectors.append(int(np.argmax(SECTORS @ shown[:, 2])))
        while time - self._times[0] > self.LONGEST:
            for queue in (self._times, self._turns, self._readings, self._sectors, self._smoothed,
                          self._slow):
                queue.popleft()
        if time - self._fitted >= 0.2 and len(self._times) > 10:
            self._fitted = time
            self._fit(time)

    @staticmethod
    def _stand(turn):
        """Work out where you are standing: the side the screen faces, or the bottom edge if it lies flat."""
        towards = turn[:, 2] - turn[:, 1]
        towards = np.array([towards[0], towards[1], 0])
        towards = towards / np.linalg.norm(towards) if np.linalg.norm(towards) > 0.1 else np.array([1.0, 0, 0])
        up = np.array([0.0, 0, 1])
        return np.array([np.cross(up, towards), up, towards])

    def _fit(self, time):
        times, readings, sectors = np.array(self._times), np.array(self._readings), np.array(self._sectors)
        smoothed, slow = np.array(self._smoothed), np.array(self._slow)
        # Some rooms have steel in every wall. A slightly rough answer beats none.
        direction = self.DIRECTION if time - self._started < self.PATIENCE else self.SETTLE
        length, worst = time - times[0], None
        for stretch in [length, *np.arange(self.LONGEST - self.STEP, self.SHORTEST - 1e-6, -self.STEP)]:
            if stretch > length:
                continue
            start = int(np.searchsorted(times, time - stretch))
            bias, error, kept = fit(readings[start:], self.EVEN)
            covered = np.bincount(sectors[start:][kept], minlength=len(SECTORS)) >= self.DWELL
            self.residual, self.limit, self._hasty = error, self.EVEN, False
            if error < self.limit and covered.sum() >= self.ENOUGH:
                # Every one, even those set aside above: passing a magnet and standing at a desk look the same, and
                # starting over costs seconds where a wrong answer spoils the whole scan.
                usable = slow[start:]
                self._hasty = usable.sum() < self.MOMENTS
                if not self._hasty:
                    uneven = field.unevenness(smoothed[start:][usable], readings[start:][usable])
                    if uneven > direction:
                        self.residual, self.limit = uneven, direction
            if self.residual < self.limit:
                break
            worst = worst or (self.residual, self.limit)
        if worst is None or covered.sum() > self.ENOUGH + 1:
            self._going = time
        self._even = self.residual < self.limit and time - self._going < self.STUCK
        if not self._even and worst:
            self.residual, self.limit = worst
        if not self._even:
            self._covered[:] = False
            return
        self._covered, self.bias = covered, bias
        self.done = bool(covered.sum() >= NEEDED) and not self._hasty

    def save(self, path):
        np.savez(path, times=np.array(self._times), turns=np.array(self._turns), readings=np.array(self._readings))

    def _target(self):
        facing = (self._view @ self._turns[-1])[:, 2]
        return int(np.argmax(np.where(self._covered, -2, SECTORS @ facing)))

    @property
    def note(self):
        if self._view is None:
            return "Waiting for the phone"
        if not self._even:
            return "Too much metal here. Walk further from the desk"
        if self._hasty:
            return "Turn the phone more slowly"
        return f"Point the screen {NAMES[self._target()]}"

    def state(self):
        if self._view is None:
            return None
        return {"turn": (self._view @ self._turns[-1]).round(4).ravel().tolist(), "covered": self._covered.tolist(),
                "target": self._target(), "progress": min(1.0, float(self._covered.sum() / NEEDED)),
                "residual": None if self.residual is None else round(self.residual, 1), "limit": self.limit,
                "even": self._even}
