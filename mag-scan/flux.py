"""The smooth field between the scanned cubes: lines that follow it, its strongest spot, and what to frame."""

import numpy as np
from scipy.ndimage import gaussian_filter, map_coordinates

MOST_LINES = 48
# Share of the strongest field where lines begin, and where they end.
BEGIN, END = 0.3, 0.06
# In empty air the map still shows a few µT of noise, and lines through noise would look like a find.
QUIET = 5.0
# How far, in cubes, a reading speaks for its surroundings, and how thin the readings may get before it is a guess.
SPREAD, THINNEST = 1.0, 0.05


class Space:
    """The field anywhere near the readings, blended from the cubes around."""

    def __init__(self, arrays, size, box=None):
        cells, counts, vectors = arrays
        low, high = (cells.min(0), cells.max(0)) if box is None else box
        inside = ((cells >= low) & (cells <= high)).all(1)
        cells, counts, vectors = cells[inside], counts[inside], vectors[inside]
        self._size, self._corner = size, np.asarray(low) - 4
        shape, at = np.asarray(high) - low + 9, tuple((cells - self._corner).T)
        weights, filled, sums = np.zeros(shape), np.zeros(shape), np.zeros((3, *shape))
        weights[at], filled[at] = np.minimum(counts, 4), 1
        sums[(slice(None), *at)] = vectors.T * weights[at]
        self._weights, self._filled = gaussian_filter(weights, SPREAD), gaussian_filter(filled, SPREAD)
        self._sums = [gaussian_filter(part, SPREAD) for part in sums]

    def at(self, points):
        """(field in µT, whether it is known) at each point in mm."""
        places = (np.asarray(points) / self._size - self._corner - 0.5).T

        def read(values):
            return map_coordinates(values, places, order=1, cval=0)
        known = read(self._filled) > THINNEST
        weights = np.where(known, read(self._weights), 1)
        return np.stack([read(part) for part in self._sums], axis=1) / weights[:, None], known


def follow(at, seeds, step, count, weakest):
    """One path per seed, running the way the field points, by fourth-order Runge-Kutta from the seed both ways."""
    halves = []
    for way in (-1, 1):
        points, alive, path = np.array(seeds, float), np.ones(len(seeds), bool), []

        def slope(places):
            field, known = at(places)
            strength = np.linalg.norm(field, axis=1)
            nonlocal alive
            alive = alive & known & (strength > weakest)
            return way * field / np.maximum(strength, 1e-12)[:, None]
        for _ in range(count):
            first = slope(points)
            second = slope(points + step / 2 * first)
            third = slope(points + step / 2 * second)
            fourth = slope(points + step * third)
            points = np.where(alive[:, None], points + step / 6 * (first + 2 * second + 2 * third + fourth), points)
            path.append((points, alive))
            if not alive.any():
                break
        halves.append(path)
    return [np.array([*(points[n] for points, alive in reversed(halves[0]) if alive[n]), seed,
                      *(points[n] for points, alive in halves[1] if alive[n])]) for n, seed in enumerate(np.asarray(seeds, float))]


def _dense(cells, counts):
    """First and last cube of the part that holds nearly all readings, so that strays do not count."""
    low, high = [], []
    for along in cells.T:
        order = np.argsort(along)
        share = np.cumsum(counts[order]) / counts.sum()
        start, end = along[order][np.searchsorted(share, (0.05, 0.95))]
        # The outer twentieths of an even sweep are real, so put their width back.
        margin = round(0.06 * (end - start)) + 1
        low.append(max(along.min(), start - margin))
        high.append(min(along.max(), end + margin))
    return np.array(low), np.array(high)


def _seeds(space, cells, strength, size):
    strong = cells[strength > BEGIN * strength.max()] + 0.5
    # A sharp hotspot may be only a few cubes wide, so start from around their middles as well.
    around = np.vstack([np.zeros(3), np.eye(3), -np.eye(3)]) * 0.8
    points = (strong[:, None] + around).reshape(-1, 3) * size
    field, known = space.at(points)
    found = np.linalg.norm(field, axis=1) * known
    order = np.argsort(-found)[:np.count_nonzero(found > BEGIN * strength.max())]
    # One from each block, so that they spread over the whole strong region.
    _, firsts = np.unique(points[order] // (1.5 * size), axis=0, return_index=True)
    chosen = order[np.sort(firsts)]
    if len(chosen) > 2 * MOST_LINES:
        chosen = chosen[np.linspace(0, len(chosen) - 1, 2 * MOST_LINES).astype(int)]
    return points[chosen]


def picture(arrays, size):
    """What to draw and where to look, in mm and µT, or None if nothing has been scanned."""
    cells, counts, _ = arrays
    if not len(cells):
        return None
    box = _dense(cells, counts)
    space = Space(arrays, size, box)
    cells = cells[((cells >= box[0]) & (cells <= box[1])).all(1)]
    field, _ = space.at((cells + 0.5) * size)
    strength = np.linalg.norm(field, axis=1)
    peak, lines = strength.max(), []
    if peak > QUIET:
        for path in follow(space.at, _seeds(space, cells, strength, size), size / 2, 80, END * peak):
            middle = np.linalg.norm(space.at(path)[0], axis=1)
            lines.append(np.column_stack([path, middle]))
    return {"lines": _apart(lines, size), "peak": round(float(peak), 1),
            "box": [(box[0] * size).tolist(), ((box[1] + 1) * size).tolist()],
            "hotspot": ((cells[strength.argmax()] + 0.5) * size).tolist()}


def _apart(lines, gap):
    """Leave out short lines, and lines that mostly retrace a stronger one."""
    kept = []
    for line in lines:
        if len(line) < 6 or len(kept) == MOST_LINES:
            continue
        if kept:
            drawn = np.concatenate(kept)[:, :3]
            nearest = np.sqrt(((line[::3, None, :3] - drawn) ** 2).sum(2).min(1))
            if np.median(nearest) < gap:
                continue
        kept.append(line[::2] if len(line) % 2 else np.vstack([line[::2], line[-1]]))
    return [line.round(1).tolist() for line in kept]
