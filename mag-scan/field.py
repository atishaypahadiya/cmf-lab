"""The physics: turning readings into world directions, removing the Earth, finding mains hum, filling the grid."""

import math
from collections import deque

import numpy as np
from scipy.optimize import least_squares
from scipy.signal import detrend

# How deep the chip sits behind the glass. Too small to measure with the camera, and it hardly matters.
CHIP_DEPTH_MM = -4.0


class Unclear(Exception):
    """The movement did not contain enough to work out an answer. The text says what to do differently."""


def matrix(quaternion):
    """The turn from phone to world axes, from Android's (x, y, z, w)."""
    x, y, z, w = np.asarray(quaternion, float) / np.linalg.norm(quaternion)
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def between(start, end, part):
    start, end = np.asarray(start, float), np.asarray(end, float)
    # A quaternion and its negative are the same turn, so take the near one.
    if start @ end < 0:
        end = -end
    mixed = start + (end - start) * part
    return mixed / np.linalg.norm(mixed)


def nearest_turn(mixed):
    u, _, v = np.linalg.svd(mixed)
    return u @ np.diag([1, 1, np.linalg.det(u @ v)]) @ v


def mean_turn(turns):
    return nearest_turn(np.mean(turns, axis=0))


def angle(one, other):
    """Degrees between two turns."""
    return math.degrees(math.acos(min(1, max(-1, (np.trace(one.T @ other) - 1) / 2))))


def ball(readings):
    """(centre, radius) of the ball that readings lie on."""
    middle = readings.mean(0)
    away = readings - middle
    solved = np.linalg.lstsq(np.c_[2 * away, np.ones(len(away))], (away ** 2).sum(1), rcond=1e-6)[0]
    return middle + solved[:3], float(np.sqrt(max(0.0, solved[3] + solved[:3] @ solved[:3])))


def unevenness(turns, readings):
    """RMS of what is left after taking off one field fixed to the phone and one fixed to the room."""
    mean = turns.mean(0)
    normal = np.block([[np.eye(3), mean], [mean.T, np.eye(3)]])
    sums = np.concatenate([np.einsum("nij,nj->i", turns, readings), readings.sum(0)]) / len(turns)
    solved = np.linalg.lstsq(normal, sums, rcond=1e-6)[0]
    misses = np.einsum("nji,j->ni", turns, solved[:3]) + solved[3:] - readings
    return float(np.sqrt((misses ** 2).sum(1).mean()))


# Mains

def alias(hz, rate):
    """Where a steady tone shows up when it is sampled too slowly to follow."""
    return abs(hz - round(hz / rate) * rate)


def visible(hz, rate):
    """Whether the folded tone is clear of slow hand movement and of the edge where it would cancel itself."""
    return Hum.LOBE < alias(hz, rate) < rate / 2 - Hum.LOBE


def best_period_us(mains):
    """The two rates this phone's magnetometer offers are 50 and 40 Hz."""
    return next((period for period in (20_000, 25_000) if visible(mains, 1e6 / period)), 20_000)


class Hum:
    """Strength of mains hum over the last second or so, in µT RMS."""
    WINDOW, PADDED, LOBE = 64, 1000, 1.7
    # What must be noticeable for silence to mean there is none.
    FAINT = 0.5
    # This phone makes a tone of about 0.01 µT of its own at 10 Hz, just where 60 Hz folds to.
    OWN = 0.05
    _taper = np.hanning(WINDOW)

    def __init__(self, mains):
        self._mains = mains
        self._times, self._readings = deque(maxlen=self.WINDOW), deque(maxlen=self.WINDOW)

    def add(self, time, reading):
        """The level now, 0 for none, or None when it cannot be told, as when passing a strong magnet quickly."""
        if self._times and not 0 < time - self._times[-1] < 0.04:
            self._times.clear()
            self._readings.clear()
        self._times.append(time)
        self._readings.append(reading)
        if len(self._times) < self.WINDOW:
            return None
        rate = (self.WINDOW - 1) / (self._times[-1] - self._times[0])
        if not visible(self._mains, rate):
            return None
        tapered = detrend(np.array(self._readings), axis=0) * self._taper[:, None]
        spectrum = np.abs(np.fft.rfft(tapered, self.PADDED, axis=0)) * 2 / self._taper.sum()
        power = (spectrum ** 2).sum(1) / 2
        frequencies = np.fft.rfftfreq(self.PADDED, 1 / rate)
        off = np.abs(frequencies - alias(self._mains, rate))
        line = power[off.argmin()]
        # Tremor and movement spread over many frequencies and mains does not, so compare with both sides.
        around = power[(off > self.LOBE) & (off < 2.5 * self.LOBE)].mean()
        if line > 6 * around and line > self.OWN ** 2:
            return math.sqrt(line - around)
        return 0.0 if math.sqrt(6 * around) < self.FAINT else None

    def middle(self):
        return self._times[self.WINDOW // 2]


# Grid

class Grid:
    """Readings sorted into cubes."""

    def __init__(self, size_mm):
        self.size, self.clears = size_mm, 0
        self.clear()

    def clear(self):
        self._cells, self._changed, self.samples = {}, set(), 0
        self.clears += 1

    def cell_of(self, position):
        return tuple(math.floor(value / self.size) for value in position)

    def centre(self, cell):
        return tuple((index + 0.5) * self.size for index in cell)

    def add(self, position, anomaly):
        cell = self.cell_of(position)
        sums = self._cells.setdefault(cell, np.zeros(7))
        sums += (1, np.linalg.norm(anomaly), *anomaly, 0, 0)
        self._changed.add(cell)
        self.samples += 1

    def add_hum(self, position, level):
        cell = self.cell_of(position)
        if cell in self._cells:
            self._cells[cell] += (0, 0, 0, 0, 0, 1, level)
            self._changed.add(cell)

    def _row(self, cell):
        count, strength, x, y, z, hums, hum = self._cells[cell]
        return [*cell, int(count), *(round(float(value / count), 3) for value in (strength, x, y, z)),
                round(float(hum / hums), 3) if hums else None]

    def rows(self):
        """[i, j, k, readings, |ΔB|, ΔBx, ΔBy, ΔBz, mains] for every cube, all means in µT.

        Mains is None where it could not be told.
        """
        return [self._row(cell) for cell in sorted(self._cells)]

    def arrays(self):
        """(cubes, readings in each, mean field in µT)."""
        sums = np.array(list(self._cells.values())).reshape(-1, 7)
        return (np.array(list(self._cells), int).reshape(-1, 3), sums[:, 0],
                sums[:, 2:5] / np.maximum(sums[:, :1], 1))

    def changed(self):
        rows = [self._row(cell) for cell in self._changed]
        self._changed = set()
        return rows

    def peak(self):
        return max((sums[1] / sums[0] for sums in self._cells.values()), default=0.0)

    def hum_peak(self):
        return max((sums[6] / sums[5] for sums in self._cells.values() if sums[5]), default=0.0)


# Where the chip sits

def dipole(away, moment):
    """Field in µT at points `away` mm from a small magnet, for a moment in µT mm³."""
    distance = np.linalg.norm(away, axis=-1, keepdims=True)
    unit = away / distance
    return (3 * unit * (unit @ moment)[..., None] - moment) / distance ** 3


def solve_offset(turns, centres, fields):
    """((dx, dy) of the chip from the tag's centre in mm, its uncertainty), from a sweep past a fixed magnet.

    The magnet's place and strength are unknown too. Turning the phone moves the chip around the tag, and that
    is what separates the chip's place from the magnet's.
    """
    turns, centres, fields = map(np.asarray, (turns, centres, fields))
    strength = np.linalg.norm(fields, axis=1)
    if strength.max(initial=0) < 30:
        raise Unclear("No magnet found. Pass closer to it")
    weight = 1 / (2 + 0.05 * strength)[:, None]

    def moment_for(away):
        distance = np.linalg.norm(away, axis=1)[:, None, None]
        unit = (away / distance[:, 0])[:, :, None]
        design = (3 * unit @ unit.transpose(0, 2, 1) - np.eye(3)) / distance ** 3 * weight[:, :, None]
        return np.linalg.lstsq(design.reshape(-1, 3), (fields * weight).reshape(-1), rcond=None)[0]

    def misses(unknown):
        away = centres + turns @ np.array([*unknown[:2], CHIP_DEPTH_MM]) - unknown[2:]
        # A magnet inside the chip would fit anything, so keep it at arm's length.
        away = away * np.maximum(1, 5 / np.linalg.norm(away, axis=1))[:, None]
        return ((dipole(away, moment_for(away)) - fields) * weight).reshape(-1)

    near, best = strength.argmax(), None
    for x in (-25, 0, 25):
        for y in (-60, -20, 20, 60):
            chip = centres[near] + turns[near] @ np.array([x, y, CHIP_DEPTH_MM])
            for depth in (-25, 25):
                found = least_squares(misses, [x, y, *(chip + turns[near] @ np.array([0, 0, depth]))],
                                      loss="soft_l1", x_scale=20, max_nfev=60)
                best = found if best is None or found.cost < best.cost else best
    freedom = max(1, len(best.fun) - 8)
    spread = np.linalg.pinv(best.jac.T @ best.jac, rcond=1e-12) * 2 * best.cost / freedom
    doubt = float(np.sqrt(np.diag(spread)[:2].max()))
    weakest = np.linalg.svd(best.jac, compute_uv=False)
    if weakest[-1] < 1e-3 * weakest[0] or doubt > 8:
        raise Unclear("Turn the phone a quarter turn while passing the magnet")
    if abs(best.x[0]) > 40 or abs(best.x[1]) > 85:
        raise Unclear("That puts the chip outside the phone. Keep the magnet still and try again")
    return (float(best.x[0]), float(best.x[1])), doubt
