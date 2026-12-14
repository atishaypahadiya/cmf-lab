import math
import time
import unittest

import numpy as np

import field
import flux


def filled(field_at, reach=(12, 4, 12), size=5):
    """A grid with a reading in the middle of every cube."""
    grid = field.Grid(size)
    for cell in np.ndindex(*(2 * n for n in reach)):
        at = grid.centre(np.subtract(cell, reach))
        grid.add(at, field_at(np.array(at)))
    return grid


def magnet(at, centre=np.array([0.0, -40.0, 0.0])):
    return field.dipole(at - centre, np.array([4e6, 0.0, 0.0]))


class Following(unittest.TestCase):
    def test_goes_round_a_circle_without_drifting(self):
        def around(points):
            return np.stack([-points[:, 1], points[:, 0], np.zeros(len(points))], axis=1), np.ones(len(points), bool)
        path = flux.follow(around, np.array([[40.0, 0, 0]]), step=4, count=70, weakest=0)[0]
        self.assertGreater(len(path), 130)
        np.testing.assert_allclose(np.linalg.norm(path[:, :2], axis=1), 40, atol=0.01)
        self.assertGreater(np.linalg.norm(path[70] - path[0]), 10)

    def test_follows_a_magnets_known_lines(self):
        # Along a line from a small magnet, distance over the square of the sine of the angle to its axis is constant.
        moment = np.array([0, 0, 1e6])
        path = flux.follow(lambda points: (field.dipole(points, moment), np.linalg.norm(points, axis=1) > 20),
                           np.array([[60.0, 0, 0]]), step=2.5, count=60, weakest=0)[0]
        distance = np.linalg.norm(path, axis=1)
        sine = np.hypot(path[:, 0], path[:, 1]) / distance
        np.testing.assert_allclose(distance / sine ** 2, 60, rtol=0.002)
        self.assertLess(path[0, 2] * path[-1, 2], 0)

    def test_runs_the_way_the_field_points_on_both_sides_of_the_start(self):
        path = flux.follow(lambda points: (np.tile([0.0, 3.0, 0.0], (len(points), 1)), np.abs(points[:, 1]) < 30),
                           np.array([[1.0, 2.0, 3.0]]), step=5, count=20, weakest=0)[0]
        self.assertTrue((np.diff(path[:, 1]) > 4.9).all())
        self.assertLess(path[0, 1], -20)
        self.assertGreater(path[-1, 1], 20)
        self.assertLess(np.abs(path[:, 1]).max(), 30)

    def test_stops_where_the_field_fades(self):
        def fading(points):
            return np.stack([np.exp(-np.abs(points[:, 0]) / 20), *np.zeros((2, len(points)))], axis=1), np.ones(len(points), bool)
        path = flux.follow(fading, np.array([[0.0, 0, 0]]), step=2, count=100, weakest=0.1)[0]
        self.assertAlmostEqual(path[-1, 0], 20 * math.log(10), delta=3)


class Picture(unittest.TestCase):
    def test_field_between_cubes_is_smooth_and_unknown_outside(self):
        space = flux.Space(filled(lambda at: np.array([10.0, -5.0, at[0] / 10])).arrays(), 5)
        found, known = space.at(np.array([[1.3, 2.2, -7.9], [20, 0, 20], [0, 0, 300]]))
        self.assertEqual(known.tolist(), [True, True, False])
        np.testing.assert_allclose(found[0], (10, -5, 0.13), atol=0.1)
        np.testing.assert_allclose(found[1], (10, -5, 2), atol=0.1)

    def test_lines_start_only_where_the_field_is_strong(self):
        grid = filled(magnet)
        lines = flux.picture(grid.arrays(), 5)["lines"]
        self.assertGreater(len(lines), 4)
        self.assertLessEqual(len(lines), flux.MOST_LINES)
        peak = max(point[3] for line in lines for point in line)
        for line in lines:
            self.assertGreater(max(point[3] for point in line), 0.28 * peak)
            places = np.array(line)[:, :3]
            self.assertLess(np.linalg.norm(np.diff(places, axis=0), axis=1).max(), 8)

    def test_lines_bend_as_the_magnets_do(self):
        moment, centre = np.array([4e6, 0, 0]), np.array([0.0, -40.0, 0.0])
        agree = []
        for line in flux.picture(filled(magnet).arrays(), 5)["lines"]:
            points = np.array(line)
            ways, middles = np.diff(points[:, :3], axis=0), (points[1:, :3] + points[:-1, :3]) / 2
            wanted = field.dipole(middles - centre, moment)
            near = np.sum(ways * wanted, axis=1) / np.linalg.norm(ways, axis=1) / np.linalg.norm(wanted, axis=1)
            # Past the last readings a line only coasts.
            agree.extend(near[(np.abs(middles) < (55, 15, 55)).all(1)])
        self.assertGreater(len(agree), 50)
        self.assertGreater(np.percentile(agree, 5), 0.98)

    def test_a_sharp_hotspot_still_gets_lines(self):
        close = np.array([0.0, -24.0, 0.0])
        lines = flux.picture(filled(lambda at: field.dipole(at - close, np.array([4e5, 0, 0]))).arrays(), 5)["lines"]
        self.assertGreaterEqual(len(lines), 5)

    def test_no_lines_from_noise_alone(self):
        random = np.random.default_rng(0)
        self.assertEqual(flux.picture(filled(lambda at: random.normal(0, 0.8, 3)).arrays(), 5)["lines"], [])

    def test_framed_on_where_the_readings_are(self):
        grid = filled(magnet)
        low, high = np.array(flux.picture(grid.arrays(), 5)["box"])
        np.testing.assert_allclose(high - low, (120, 40, 120), atol=1)
        for far in ((900, 0, 0), (0, -700, 300), (40, 600, -800)):
            grid.add(far, (400, 0, 0))
        low, high = np.array(flux.picture(grid.arrays(), 5)["box"])
        np.testing.assert_allclose(high - low, (120, 40, 120), atol=15)

    def test_hotspot_is_where_the_field_is_strongest_and_not_a_stray_cube(self):
        grid = filled(magnet)
        grid.add((900, 0, 0), (5000, 0, 0))
        spot = flux.picture(grid.arrays(), 5)["hotspot"]
        self.assertLess(math.hypot(spot[0], spot[2]), 12)
        self.assertLess(spot[1], 0)

    def test_nothing_scanned_gives_nothing(self):
        self.assertIsNone(flux.picture(field.Grid(5).arrays(), 5))

    def test_is_quick_enough_to_redraw_while_scanning(self):
        grid = filled(magnet, reach=(24, 6, 24))
        flux.picture(grid.arrays(), 5)
        start = time.perf_counter()
        flux.picture(grid.arrays(), 5)
        self.assertLess(time.perf_counter() - start, 0.4)


if __name__ == "__main__":
    unittest.main()
