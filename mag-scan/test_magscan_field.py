import math
import unittest

import numpy as np
from scipy.spatial.transform import Rotation

import field

EARTH = np.array([4.0, -42.0, 21.0])
BIAS = np.array([-210.0, -130.0, -95.0])


def tilts(count, degrees, seed=1):
    random = np.random.default_rng(seed)
    return Rotation.from_rotvec(np.radians(random.uniform(-degrees, degrees, (count, 3)))).as_matrix()


def measured(turns, earth=EARTH, bias=BIAS, noise=0.0, seed=2):
    """What a phone with its own magnetism reads at each orientation."""
    return np.einsum("nji,j->ni", turns, earth) + bias + np.random.default_rng(seed).normal(0, noise, (len(turns), 3))


class Turning(unittest.TestCase):
    def test_quaternions_in_android_order(self):
        half = math.sqrt(0.5)
        np.testing.assert_allclose(field.matrix((0, 0, half, half)) @ [1, 0, 0], [0, 1, 0], atol=1e-12)
        for turn in Rotation.random(20, random_state=3):
            np.testing.assert_allclose(field.matrix(turn.as_quat()), turn.as_matrix(), atol=1e-12)

    def test_a_point_between_two_turns(self):
        start, end = Rotation.identity().as_quat(), Rotation.from_euler("z", 10, degrees=True).as_quat()
        for sign in (1, -1):
            middle = field.between(start, sign * end, 0.5)
            np.testing.assert_allclose(field.matrix(middle), Rotation.from_euler("z", 5, degrees=True).as_matrix(),
                                       atol=1e-6)

    def test_the_mean_of_noisy_turns(self):
        true = Rotation.random(random_state=4).as_matrix()
        self.assertLess(field.angle(field.mean_turn(true @ tilts(400, 5)), true), 0.6)


class EarthField(unittest.TestCase):
    def test_tells_the_earth_from_the_phone_itself(self):
        bias, strength = field.ball(measured(tilts(400, 60), noise=0.3))
        np.testing.assert_allclose(bias, BIAS, atol=0.3)
        self.assertAlmostEqual(strength, np.linalg.norm(EARTH), delta=0.3)
        turns = tilts(400, 60)
        even = measured(turns, noise=0.3)
        self.assertLess(field.unevenness(turns, even), 0.7)
        self.assertGreater(field.unevenness(turns, even + np.random.default_rng(1).normal(0, 6, even.shape)), 7)

    def test_tilting_in_free_air_shows_nothing(self):
        bias, _ = field.ball(measured(tilts(300, 60)))
        other = tilts(200, 170, seed=9)
        left = np.einsum("nij,nj->ni", other, measured(other) - bias) - EARTH
        self.assertLess(np.abs(left).max(), 1e-6)

    def test_an_anomaly_survives_in_world_directions(self):
        magnet = np.array([0.0, 30.0, -12.0])
        for turn in tilts(20, 170, seed=5):
            reading = turn.T @ (EARTH + magnet) + BIAS
            np.testing.assert_allclose(turn @ (reading - BIAS) - EARTH, magnet, atol=1e-9)


class Mains(unittest.TestCase):
    def test_where_mains_folds_to(self):
        for mains, rate, wanted in ((60, 50, 10), (60, 100, 40), (50, 40, 10), (60, 200, 60), (50, 50, 0), (60, 40, 20)):
            self.assertAlmostEqual(field.alias(mains, rate), wanted)

    def meter(self, signal, rate=50.0, count=200, mains=60, noise=0.2):
        hum, random = field.Hum(mains), np.random.default_rng(6)
        for n in range(count):
            t = 1000 + n / rate
            level = hum.add(t, np.asarray(signal(t)) + random.normal(0, noise, 3))
        return level

    def test_measures_mains_through_the_fold(self):
        # 3 µT peak along one axis and 4 along another is 5 / sqrt(2) µT RMS.
        level = self.meter(lambda t: np.array([3, 4, 0]) * math.sin(2 * math.pi * 60 * t) + [100, 0, 50])
        self.assertAlmostEqual(level, 5 / math.sqrt(2), delta=0.15)

    def test_follows_the_rate_the_sensor_really_has(self):
        level = self.meter(lambda t: [2 * math.sin(2 * math.pi * 60 * t), 0, 0], rate=48.7)
        self.assertAlmostEqual(level, 2 / math.sqrt(2), delta=0.15)

    def test_quiet_air_and_moving_through_a_field_read_zero(self):
        self.assertEqual(self.meter(lambda t: [0, 0, 0]), 0)
        self.assertEqual(self.meter(lambda t: [8 * t, 0, 0]), 0)
        self.assertIn(self.meter(lambda t: [60 * math.tanh(t - 1002), 8 * t, 0]), (0, None))

    def test_says_when_a_magnet_drowns_it_out(self):
        def passing(t):
            return np.array([300 / (1 + (8 * (t - 1003.3)) ** 2), 0, 0])
        self.assertIsNone(self.meter(passing))
        self.assertIsNone(self.meter(lambda t: passing(t) + [2 * math.sin(2 * math.pi * 60 * t), 0, 0]))

    def test_hand_tremor_is_not_mains(self):
        random = np.random.default_rng(7)
        # Tremor wanders between 8 and 12 Hz, where a mains line stays put.
        waves = [(f, random.uniform(0, 7), random.normal()) for f in np.arange(7.5, 12.5, 0.13)]
        level = self.meter(lambda t: [sum(a * 0.3 * math.sin(2 * math.pi * f * t + p) for f, p, a in waves), 0, 0])
        self.assertTrue(level is None or level < 0.8)

    def test_the_phones_own_faint_tone_is_not_mains(self):
        level = self.meter(lambda t: [0.02 * math.sin(2 * math.pi * 10 * t), 0, 0], noise=0.001)
        self.assertEqual(level, 0)

    def test_a_gap_starts_over(self):
        hum = field.Hum(60)
        for n in range(field.Hum.WINDOW - 1):
            hum.add(n / 50, [0, 0, 0])
        self.assertIsNone(hum.add(9, [0, 0, 0]))

    def test_says_when_mains_cannot_be_seen(self):
        self.assertFalse(field.visible(50, 50))
        self.assertFalse(field.visible(60, 40))
        self.assertTrue(field.visible(60, 50))
        self.assertEqual(field.best_period_us(60), 20_000)
        self.assertEqual(field.best_period_us(50), 25_000)


class Voxels(unittest.TestCase):
    def test_bins_by_floor_on_both_sides_of_zero(self):
        grid = field.Grid(5)
        self.assertEqual(grid.cell_of((0, 4.99, 5)), (0, 0, 1))
        self.assertEqual(grid.cell_of((-0.01, -5, -5.01)), (-1, -1, -2))
        np.testing.assert_allclose(grid.centre((-1, 0, 2)), (-2.5, 2.5, 12.5))

    def test_averages_strength_and_direction_separately(self):
        grid = field.Grid(5)
        grid.add((1, 1, 1), (3, 4, 0))
        grid.add((2, 2, 2), (-3, -4, 0))
        (cell,) = grid.rows()
        self.assertEqual(cell[:4], [0, 0, 0, 2])
        self.assertAlmostEqual(cell[4], 5)
        np.testing.assert_allclose(cell[5:8], (0, 0, 0))

    def test_mains_is_its_own_channel(self):
        grid = field.Grid(5)
        grid.add((1, 1, 1), (1, 0, 0))
        grid.add_hum((1, 1, 1), 2.0)
        grid.add_hum((1, 1, 1), 4.0)
        grid.add_hum((99, 1, 1), 4.0)
        grid.add((51, 1, 1), (1, 0, 0))
        self.assertEqual([row[8] for row in grid.rows()], [3.0, None])
        self.assertEqual(grid.hum_peak(), 3.0)

    def test_reports_only_what_changed(self):
        grid = field.Grid(5)
        grid.add((1, 1, 1), (1, 0, 0))
        grid.add((51, 1, 1), (1, 0, 0))
        self.assertEqual(len(grid.changed()), 2)
        self.assertEqual(grid.changed(), [])
        grid.add((51, 1, 1), (1, 0, 0))
        self.assertEqual([row[:4] for row in grid.changed()], [[10, 0, 0, 2]])
        self.assertEqual(grid.peak(), 1)


class SensorPlace(unittest.TestCase):
    MAGNET, MOMENT, CHIP = np.array([10.0, -20.0, 480.0]), np.array([2e6, -5e6, 3e6]), np.array([21.0, 57.0, -4.0])

    def sweep(self, quarter_turn, count=250):
        random, steps = np.random.default_rng(8), np.linspace(0, 1, count)
        turns = Rotation.from_euler("zxy", np.c_[90 * quarter_turn * steps, 8 * np.sin(9 * steps), 8 * np.cos(7 * steps)],
                                    degrees=True).as_matrix()
        chip = self.MAGNET + np.c_[50 * np.sin(14 * steps), 45 * np.cos(11 * steps), 35 + 6 * np.sin(5 * steps)]
        centres = chip - turns @ self.CHIP + random.normal(0, 0.7, (count, 3))
        fields = field.dipole(chip - self.MAGNET, self.MOMENT) + random.normal(0, 0.5, (count, 3))
        return turns, centres, fields

    def test_finds_the_chip_from_one_sweep_past_a_magnet(self):
        (x, y), doubt = field.solve_offset(*self.sweep(quarter_turn=1))
        self.assertAlmostEqual(x, 21, delta=3)
        self.assertAlmostEqual(y, 57, delta=3)
        self.assertLess(doubt, 3)

    def test_refuses_without_the_turn_that_makes_it_knowable(self):
        turns, centres, fields = self.sweep(quarter_turn=0)
        still = np.repeat(turns[:1], len(turns), axis=0)
        with self.assertRaises(field.Unclear):
            field.solve_offset(still, centres, fields)

    def test_refuses_without_a_magnet(self):
        turns, centres, fields = self.sweep(quarter_turn=1)
        with self.assertRaises(field.Unclear):
            field.solve_offset(turns, centres, fields * 0)


if __name__ == "__main__":
    unittest.main()
