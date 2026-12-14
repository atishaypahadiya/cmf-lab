"""Where the phone is: finding the tag, its place in the room, the lens, and matching the two clocks.

World axes are fixed to the Mac's camera, in mm, as seen from the chair: x to the right, y up, z towards you.
"""

from bisect import bisect_left
from collections import deque

import cv2
import numpy as np

import field

WORLD_FROM_CAMERA = np.diag([-1.0, -1.0, 1.0])
# Typical for a laptop camera, used until the real one has been worked out.
TYPICAL_FOCAL = 0.75
WORST_ERROR_PX = 3
# The Mac camera's 16:9 pictures leave out a fifth of the height. This shape sees the most, at the same zoom.
PICTURE = (1328, 1760)


def board(side, apart):
    """Corners of the two tags in phone axes, from the middle of the screen, in the order the detector reports them."""
    half = side / 2
    square = np.array([[-half, half, 0], [half, half, 0], [half, -half, 0], [-half, -half, 0]])
    return {0: square + (0, apart / 2, 0), 1: square - (0, apart / 2, 0)}


def full_width(shape):
    """What a picture's width would be without its sides trimmed. The lens is kept as a share of this."""
    return 1912 if tuple(shape) == PICTURE else shape[1]


def lens(focal, shape):
    return np.array([[focal, 0, shape[1] / 2], [0, focal, shape[0] / 2], [0, 0, 1.0]])


class Finder:
    def __init__(self):
        settings = cv2.aruco.DetectorParameters()
        # AprilTag's own refinement is twice as exact but takes 0.3 s a picture.
        settings.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        settings.adaptiveThreshWinSizeMin, settings.adaptiveThreshWinSizeMax = 5, 45
        settings.minMarkerPerimeterRate, settings.polygonalApproxAccuracyRate = 0.015, 0.06
        settings.maxErroneousBitsInBorderRate = 0.45
        self._detector = cv2.aruco.ArucoDetector(
            cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_25h9), settings)
        self._darker = (np.linspace(0, 1, 256) ** 2.2 * 255).astype(np.uint8)

    def find(self, grey):
        """Corners of each tag in view, by its number."""
        # Darkening spreads the brightest greys apart, which brings back a screen lost in its own glare.
        return self._read(grey) or self._read(cv2.LUT(grey, self._darker))

    def _read(self, grey):
        corners, names, _ = self._detector.detectMarkers(grey)
        return {} if names is None else {int(name): found[0] for found, name in zip(corners, names.ravel()) if name < 2}


def poses(tags, board, focal, shape):
    """Both ways the board could be lying, as (turn, place, error in pixels), likeliest first."""
    found = _poses(tags, board, focal, shape)
    if len(tags) == 2 and found[0][2] > WORST_ERROR_PX:
        # Glare or a finger has moved a corner of one of them.
        return min((_poses({name: corners}, board, focal, shape) for name, corners in tags.items()),
                   key=lambda alone: alone[0][2])
    return found


def _poses(tags, board, focal, shape):
    places, view = np.concatenate([board[name] for name in tags]), lens(focal, shape)
    corners = np.concatenate([np.asarray(tags[name], float) for name in tags])
    _, turns, spots, _ = cv2.solvePnPGeneric(places, corners, view, None, flags=cv2.SOLVEPNP_IPPE)
    found = []
    for turn, spot in zip(turns, spots):
        # The quick solver is degrees out when the board squarely faces the camera, so polish its answer.
        turn, spot = cv2.solvePnPRefineLM(places, corners, view, None, turn, spot)
        error = cv2.projectPoints(places, turn, spot, view, None)[0].reshape(-1, 2) - corners
        found.append((WORLD_FROM_CAMERA @ cv2.Rodrigues(turn)[0], WORLD_FROM_CAMERA @ spot.ravel(),
                      float(np.sqrt((error ** 2).sum(1).mean()))))
    found.sort(key=lambda pose: pose[2])
    # Polishing often brings both to the same answer, and then there is no doubt left.
    return found[:1] if len(found) == 2 and field.angle(found[0][0], found[1][0]) < 2 else found


def choose(found, expected):
    """A small flat square can look nearly the same leaning either way. Only then does the gyroscope decide.

    Its heading slips when the phone is spun, so where the picture is clear, the picture wins.
    """
    found = [pose for pose in found if pose[2] < WORST_ERROR_PX]
    if not found:
        return None
    if len(found) == 1 or found[0][2] < 0.5 * found[1][2]:
        return found[0]
    return None if expected is None else min(found, key=lambda pose: field.angle(pose[0], expected))


def solve_focal(views, board, shape):
    """Focal length in pixels, from how perspective bends the board when it leans."""
    if len(views) < 12:
        raise field.Unclear("Show the tag to the camera for longer")
    views = [views[i] for i in np.linspace(0, len(views) - 1, min(len(views), 60)).astype(int)]
    flags = (cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_FIX_ASPECT_RATIO | cv2.CALIB_FIX_PRINCIPAL_POINT
             | cv2.CALIB_ZERO_TANGENT_DIST | cv2.CALIB_FIX_K1 | cv2.CALIB_FIX_K2 | cv2.CALIB_FIX_K3)
    places = [np.concatenate([board[name] for name in view]).astype(np.float32) for view in views]
    views = [np.concatenate([np.asarray(corners, np.float32) for corners in view.values()]) for view in views]
    _, solved, _, _, _, doubts, _, _ = cv2.calibrateCameraExtended(
        places, [view.reshape(-1, 1, 2) for view in views], shape[::-1],
        lens(TYPICAL_FOCAL * full_width(shape), shape), np.zeros(5), flags=flags)
    focal, doubt = float(solved[0, 0]), float(doubts[:2].max())
    if not 0 < doubt < 0.03 * focal or not 0.4 < focal / full_width(shape) < 1.6:
        raise field.Unclear("Lean the phone further while the camera can see it")
    return focal


class Clock:
    """Turns the phone's time into the Mac's. The quickest delivery is the one the network delayed least."""

    def __init__(self):
        self._gaps = deque(maxlen=2000)
        self._gap = None

    def add(self, sent, received):
        self._gaps.append(received - sent)
        if self._gap is None or self._gaps[-1] < self._gap or len(self._gaps) == self._gaps.maxlen:
            self._gap = min(self._gaps)

    def to_mac(self, time):
        return time + self._gap


class Turns:
    """The phone's recent orientations by its gyroscope, whose sense of "ahead" is arbitrary and slowly drifts."""

    def __init__(self, keep=8000):
        self._times, self._turns, self._keep = [], [], keep

    def add(self, time, quaternion):
        if self._times and time <= self._times[-1]:
            return
        self._times.append(time)
        self._turns.append(quaternion)
        if len(self._times) > 2 * self._keep:
            del self._times[:-self._keep], self._turns[:-self._keep]

    def latest(self):
        return self._times[-1] if self._times else float("-inf")

    def at(self, time):
        after = bisect_left(self._times, time)
        if not 0 < after < len(self._times) or self._times[after] - self._times[after - 1] > 0.12:
            return None
        start, end = self._times[after - 1], self._times[after]
        return field.matrix(field.between(self._turns[after - 1], self._turns[after], (time - start) / (end - start)))


def solve_lag(sights, turns):
    """Seconds between something happening and its picture arriving, from [(arrival, turn by the tag)].

    At the right delay, tag and gyroscope differ by one constant turn.
    """
    lags, spreads = np.arange(0, 0.2001, 0.005), []
    for lag in lags:
        pairs = [(seen, turns.at(time - lag)) for time, seen in sights]
        links = np.array([seen @ turn.T for seen, turn in pairs if turn is not None])
        if len(links) < 20:
            raise field.Unclear("Show the tag to the camera for longer")
        middle = field.mean_turn(links)
        # The median shrugs off the odd view that was read leaning the wrong way.
        spreads.append(np.median([field.angle(link, middle) for link in links]))
    best = int(np.argmin(spreads))
    if spreads[best] > 0.7 * min(spreads[0], spreads[-1]) or best in (0, len(lags) - 1):
        raise field.Unclear("Turn the phone faster")
    return float(lags[best])
