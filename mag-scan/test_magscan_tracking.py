import unittest

import cv2
import numpy as np
from scipy.spatial.transform import Rotation

import field
import tracking

SIDE, APART, SHAPE = 54.07, 69.52, (1080, 1920)
BOARD = tracking.board(SIDE, APART)
# Facing the camera means the glass points at the Mac, so the phone's z axis runs against the world's.
FACING = Rotation.from_euler("y", 180, degrees=True)


def tilted(x=0, y=0, z=0):
    return (FACING * Rotation.from_euler("zxy", (z, x, y), degrees=True)).as_matrix()


def seen(turn, place, focal=1400.0, noise=0.0, random=np.random.default_rng(0), names=(0, 1), shape=SHAPE):
    """Where the tags' corners land in the picture."""
    found = {}
    for name in names:
        points = (BOARD[name] @ turn.T + place) @ tracking.WORLD_FROM_CAMERA
        pixels = points[:, :2] / points[:, 2:] * focal + (shape[1] / 2, shape[0] / 2)
        found[name] = (pixels + random.normal(0, noise, (4, 2))).astype(np.float32)
    return found


def picture(turn, place, light=0.7, glare=0.0, names=(0, 1), focal=1400.0):
    """The phone's screen as the webcam would show it. `glare` lifts the black parts."""
    dictionary, cell = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_25h9), 20
    screen = np.zeros((20 * cell, 9 * cell), np.float32)
    screen[cell:-cell] = light
    for name in names:
        top = 2 * cell + 9 * cell * name
        screen[top:top + 7 * cell, cell:-cell] = cv2.aruco.generateImageMarker(dictionary, name, 7 * cell) / 255 * light
    mm = SIDE / 7 / cell
    across, up = 4.5 * cell * mm, 10 * cell * mm
    edges = np.array([[-across, up, 0], [across, up, 0], [across, -up, 0], [-across, -up, 0]])
    points = (edges @ turn.T + place) @ tracking.WORLD_FROM_CAMERA
    pixels = points[:, :2] / points[:, 2:] * focal + (SHAPE[1] / 2, SHAPE[0] / 2)
    flat = np.float32([[0, 0], [9 * cell, 0], [9 * cell, 20 * cell], [0, 20 * cell]]) - 0.5
    warp = cv2.getPerspectiveTransform(flat, pixels.astype(np.float32))
    shown = cv2.warpPerspective(screen, warp, SHAPE[::-1], flags=cv2.INTER_AREA, borderValue=0.1)
    shown = np.clip(cv2.GaussianBlur(shown, (0, 0), 0.8) + glare, 0, 1) ** (1 / 2.2)
    return (np.clip(shown + np.random.default_rng(0).normal(0, 0.012, SHAPE), 0, 1) * 255).astype(np.uint8)


class Pose(unittest.TestCase):
    def test_world_axes_as_seen_from_the_chair(self):
        # To the camera's right is the user's left, and down in the picture is down in the room.
        turn, place, _ = tracking.poses(seen(tilted(), (-100, -50, 500)), BOARD, 1400, SHAPE)[0]
        np.testing.assert_allclose(place, (-100, -50, 500), atol=0.5)
        corners = np.concatenate(list(seen(tilted(), (-100, -50, 500)).values()))
        self.assertGreater(corners[:, 0].mean(), SHAPE[1] / 2)
        self.assertGreater(corners[:, 1].mean(), SHAPE[0] / 2)

    def test_millimetres_and_turn_from_a_real_picture(self):
        finder = tracking.Finder()
        # Upright, on its side, and leaning as far as anyone would hold it.
        for turn, place in ((tilted(20, 15, 10), (40, 20, 450)), (tilted(-30, 5, 100), (-120, 40, 600)),
                            (tilted(10, -60, 0), (0, 0, 400)), (tilted(58, 0, 90), (60, 0, 450))):
            tags = finder.find(picture(turn, np.array(place)))
            self.assertEqual(sorted(tags), [0, 1])
            found, where, error = tracking.poses(tags, BOARD, 1400, SHAPE)[0]
            self.assertLess(np.linalg.norm(where - place), 0.01 * np.linalg.norm(place))
            self.assertLess(field.angle(found, turn), 2)
            self.assertLess(error, 1)

    def test_no_tag_in_an_empty_room(self):
        self.assertEqual(tracking.Finder().find(np.full(SHAPE, 90, np.uint8)), {})

    def test_either_tag_alone_gives_the_same_place(self):
        finder = tracking.Finder()
        turn, place = tilted(25, 20, 5), np.array((30, 10, 450))
        for name in (0, 1):
            tags = finder.find(picture(turn, place, names=(name,)))
            self.assertEqual(sorted(tags), [name])
            found, where, _ = tracking.choose(tracking.poses(tags, BOARD, 1400, SHAPE), turn)
            self.assertLess(np.linalg.norm(where - place), 6)
            self.assertLess(field.angle(found, turn), 3)

    def test_a_tag_cut_off_by_the_edge_leaves_the_other(self):
        shown = picture(tilted(15, 10), np.array((0, 175, 450)))
        self.assertEqual(sorted(tracking.Finder().find(shown)), [1])

    def test_one_spoiled_tag_does_not_spoil_the_other(self):
        turn, place = tilted(25, 20, 5), np.array((30, 10, 450))
        for bad in (0, 1):
            tags = seen(turn, place)
            # Glare over one corner moves it.
            tags[bad][2] += (40, -25)
            found, where, _ = tracking.choose(tracking.poses(tags, BOARD, 1400, SHAPE), turn)
            self.assertLess(np.linalg.norm(where - place), 3)
            self.assertLess(field.angle(found, turn), 2)

    def test_a_screen_too_bright_to_read_is_read_darker(self):
        shown = picture(tilted(10, 10), np.array((0, 0, 600)), light=2.5, glare=0.9)
        finder = tracking.Finder()
        self.assertEqual(finder._read(shown), {})
        tags = finder.find(shown)
        self.assertEqual(sorted(tags), [0, 1])
        _, where, _ = tracking.poses(tags, BOARD, 1400, SHAPE)[0]
        self.assertLess(np.linalg.norm(where - (0, 0, 600)), 15)

    def test_the_gyroscope_settles_which_way_it_leans(self):
        turn = tilted(6, 4)
        for seed in range(20):
            found = tracking.poses(seen(turn, np.array((0, 0, 700)), noise=0.2, random=np.random.default_rng(seed)),
                                   BOARD, 1400, SHAPE)
            self.assertLess(field.angle(tracking.choose(found, turn)[0], turn), 8)

    def test_a_phone_held_almost_square_still_locks(self):
        random = np.random.default_rng(2)
        for lean in (5, 8, 12):
            turn = tilted(lean)
            found = tracking.choose(tracking.poses(seen(turn, np.array((0, 40, 450)), noise=0.2, random=random),
                                                   BOARD, 1400, SHAPE), None)
            self.assertIsNotNone(found)
            self.assertLess(field.angle(found[0], turn), 8)

    def test_a_clear_picture_beats_a_gyroscope_that_has_slipped(self):
        for lean, yaw in ((25, 20), (20, -30), (-28, 10)):
            turn = tilted(lean, yaw)
            found = tracking.poses(seen(turn, np.array((150, 60, 500)), noise=0.2), BOARD, 1400, SHAPE)
            for slip in range(0, 360, 30):
                expected = Rotation.from_euler("y", slip, degrees=True).as_matrix() @ turn
                self.assertLess(field.angle(tracking.choose(found, expected)[0], turn), 5)

    def test_without_the_gyroscope_a_doubtful_view_is_dropped(self):
        turn, place = np.eye(3), np.zeros(3)
        self.assertIsNone(tracking.choose([(turn, place, 0.50), (turn, place, 0.55)], None))
        self.assertIsNotNone(tracking.choose([(turn, place, 0.10), (turn, place, 0.90)], None))
        self.assertIsNone(tracking.choose([(turn, place, 9.0), (turn, place, 20.0)], turn))


class Lens(unittest.TestCase):
    def views(self, degrees, count=60, focal=1520):
        random = np.random.default_rng(4)
        return [seen(tilted(*random.uniform(-degrees, degrees, 2), random.uniform(-90, 90)),
                     np.array((*random.uniform(-80, 80, 2), random.uniform(380, 600))), focal, 0.2, random)
                for _ in range(count)]

    def test_finds_the_focal_length_from_tilted_views(self):
        self.assertAlmostEqual(tracking.solve_focal(self.views(45), BOARD, SHAPE), 1520, delta=25)

    def test_one_lens_value_serves_both_shapes_of_picture(self):
        # The Mac's taller picture is the same view with its sides trimmed, not a different zoom.
        self.assertAlmostEqual(tracking.full_width((1080, 1920)), 1920)
        self.assertAlmostEqual(tracking.full_width(tracking.PICTURE), 1920 * 0.996, delta=2)
        self.assertEqual(tracking.full_width((720, 1280)), 1280)

    def test_refuses_when_every_view_was_flat(self):
        with self.assertRaises(field.Unclear):
            tracking.solve_focal(self.views(3), BOARD, SHAPE)


class Time(unittest.TestCase):
    def test_the_fastest_delivery_gives_the_clock_difference(self):
        clock = tracking.Clock()
        for sent, delay in ((10, 0.030), (11, 0.004), (12, 0.200)):
            clock.add(sent, sent + 500 + delay)
        self.assertAlmostEqual(clock.to_mac(20), 520.004)

    def test_turns_between_two_readings(self):
        track = tracking.Turns()
        for n in range(3):
            track.add(n * 0.1, Rotation.from_euler("z", 10 * n, degrees=True).as_quat())
        np.testing.assert_allclose(track.at(0.15), Rotation.from_euler("z", 15, degrees=True).as_matrix(), atol=1e-6)
        self.assertIsNone(track.at(0.25))
        self.assertIsNone(track.at(-0.1))

    def test_finds_how_late_the_camera_is(self):
        track = tracking.Turns()
        yaw = Rotation.from_euler("y", 70, degrees=True)

        def turn(t):
            return FACING * Rotation.from_euler("xyz", (30 * np.sin(3 * t), 25 * np.cos(2 * t), 20 * np.sin(t)), degrees=True)
        for t in np.arange(0, 6, 0.005):
            track.add(t, (yaw * turn(t)).as_quat())
        random = np.random.default_rng(5)
        sights = [(t, (turn(t - 0.065) * Rotation.from_rotvec(random.normal(0, 0.01, 3))).as_matrix())
                  for t in np.arange(0.3, 5.8, 1 / 30)]
        self.assertAlmostEqual(tracking.solve_lag(sights, track), 0.065, delta=0.01)
        with self.assertRaises(field.Unclear):
            tracking.solve_lag([(t, turn(1).as_matrix()) for t, _ in sights], track)


if __name__ == "__main__":
    unittest.main()
