import math
import unittest
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation, Slerp

import field
from tumble import NAMES, NEEDED, SECTORS, Tumble

EARTH, BIAS = np.array([18.0, 4.0, -41.0]), np.array([-210.0, -130.0, -95.0])
# The gyroscope's axes: z is up, and the other two point wherever they like.
AHEAD = Rotation.from_euler("z", 73, degrees=True)
VIEW = Rotation.from_matrix([[1, 0, 0], [0, 0, -1], [0, 1, 0]])


def pointing(sector):
    """The phone with its screen towards a sector, as the gyroscope reports it."""
    target = SECTORS[sector]
    axis = np.cross([0, 0, 1], target)
    size = np.linalg.norm(axis)
    angle = math.acos(np.clip(target[2], -1, 1))
    swing = Rotation.from_rotvec(axis / size * angle if size > 1e-9 else [angle, 0, 0])
    return AHEAD * VIEW * swing


FRONT = NAMES.index("towards you")


class Hand:
    def __init__(self):
        self.tumble, self.time, self.random, self.late = Tumble(), 50.0, np.random.default_rng(3), []

    def visit(self, sectors, seconds=1.2, extra=lambda turn, time: 0):
        for start, end in zip(sectors, sectors[1:]):
            between = Slerp([0, 1], Rotation.concatenate([pointing(start), pointing(end)]))
            for part in np.linspace(0, 1, int(seconds * 50)):
                if self.tumble.done:
                    return
                self.time += 0.02
                turn = between(min(1, part * 1.4)).as_matrix()
                raw = turn.T @ (EARTH + extra(turn, self.time)) + BIAS + self.random.normal(0, 0.2, 3)
                # The phone hands out an average of its last 0.16 s.
                self.late = [*self.late[-7:], raw]
                self.tumble.add(self.time, turn, np.mean(self.late, axis=0))


def desk(turn, time):
    """Beside the Mac's magnets, where the field changes as the turning phone carries its chip about."""
    return field.dipole(turn @ np.array([21.0, 57.0, 0]) + (30, 60 + 20 * math.sin(time), 120), np.array([0, 1.8e7, 4e7]))


ROUND = [FRONT, *[n for n in range(14) if n != FRONT]]


class Sectors(unittest.TestCase):
    def test_six_faces_and_eight_diagonals(self):
        self.assertEqual((len(SECTORS), len(set(NAMES))), (14, 14))
        np.testing.assert_allclose(np.linalg.norm(SECTORS, axis=1), 1)
        self.assertEqual(NAMES[int(np.argmax(SECTORS @ [0, 1, 0]))], "up")
        self.assertEqual(NAMES[int(np.argmax(SECTORS @ [-1, -1, 1]))], "down, left and towards you")

    def test_front_is_whichever_way_you_stood(self):
        for yaw in (0, 100, 250):
            for lean in (0, 40, 89):
                # Held to read it: upright, leaning back, or flat with its top away from you.
                held = Rotation.from_euler("z", yaw, degrees=True) * VIEW * Rotation.from_euler("x", -lean, degrees=True)
                tumble = Tumble()
                tumble.add(1.0, held.as_matrix(), BIAS)
                shown = np.array(tumble.state()["turn"]).reshape(3, 3)
                np.testing.assert_allclose(shown, Rotation.from_euler("x", -lean, degrees=True).as_matrix(), atol=1e-3)

    def test_fills_the_sectors_the_screen_has_pointed_to_and_no_others(self):
        hand = Hand()
        up, down = NAMES.index("up"), NAMES.index("down")
        hand.visit([FRONT, up], seconds=2)
        covered = hand.tumble.state()["covered"]
        self.assertTrue(covered[FRONT] and covered[up])
        self.assertFalse(covered[down])
        self.assertAlmostEqual(hand.tumble.state()["progress"], sum(covered) / NEEDED)

    def test_a_glimpse_does_not_count(self):
        hand = Hand()
        hand.visit([FRONT, FRONT], seconds=1)
        for _ in range(3):
            hand.time += 0.02
            hand.tumble.add(hand.time, pointing(NAMES.index("down")).as_matrix(), BIAS)
        hand.visit([FRONT, FRONT], seconds=1)
        self.assertFalse(hand.tumble.state()["covered"][NAMES.index("down")])

    def test_the_target_is_the_nearest_one_left(self):
        hand = Hand()
        hand.visit([FRONT, FRONT], seconds=1)
        state = hand.tumble.state()
        self.assertFalse(state["covered"][state["target"]])
        self.assertGreater(SECTORS[state["target"]] @ SECTORS[FRONT], 0.5)
        self.assertIn(NAMES[state["target"]], hand.tumble.note)


class Fitting(unittest.TestCase):
    def test_turning_it_every_way_finds_the_phones_own_magnetism(self):
        hand = Hand()
        hand.visit(ROUND)
        self.assertTrue(hand.tumble.done)
        np.testing.assert_allclose(hand.tumble.bias, BIAS, atol=0.5)
        self.assertLess(hand.tumble.residual, 1)

    def test_a_real_session_that_was_once_refused(self):
        # Recorded on the phone on 2026-12-13. Its compass lags its gyroscope by 80 ms, which was mistaken for metal.
        with np.load(Path(__file__).parent / "fixtures/real-tumble.npz") as real:
            tumble, finished = Tumble(), None
            for time, turn, raw in zip(real["times"], real["turns"], real["readings"]):
                tumble.add(float(time), turn.astype(float), raw.astype(float))
                if tumble.done:
                    finished = time
                    break
        self.assertIsNotNone(finished)
        self.assertLess(finished, 55)
        self.assertLess(tumble.residual, 2.5)
        np.testing.assert_allclose(tumble.bias, (-92, -92, -189), atol=4)

    def test_spinning_it_flat_is_not_enough(self):
        hand = Hand()
        flat = pointing(NAMES.index("up"))
        for n in range(1500):
            hand.time += 0.02
            turn = (Rotation.from_euler("z", n * 2, degrees=True) * flat).as_matrix()
            hand.tumble.add(hand.time, turn, turn.T @ EARTH + BIAS)
        self.assertFalse(hand.tumble.done)
        self.assertLess(hand.tumble.state()["progress"], 0.3)

    def test_starting_at_the_desk_and_walking_away_recovers(self):
        hand = Hand()
        hand.visit(ROUND * 2, extra=lambda turn, time: 2 * desk(turn, time))
        self.assertFalse(hand.tumble.done)
        self.assertGreater(hand.tumble.residual, hand.tumble.state()["limit"])
        self.assertIn("metal", hand.tumble.note)
        left = hand.time
        hand.visit(ROUND * 2)
        self.assertTrue(hand.tumble.done)
        self.assertLess(hand.time - left, 25)
        np.testing.assert_allclose(hand.tumble.bias, BIAS, atol=1.5)

    def test_is_not_fooled_by_a_desk_that_happens_to_look_even(self):
        for strength in (0.5, 1, 2):
            hand = Hand()
            hand.visit(ROUND * 2, extra=lambda turn, time: strength * desk(turn, time))
            self.assertFalse(hand.tumble.done and np.linalg.norm(hand.tumble.bias - BIAS) > 4)

    def test_spinning_too_fast_is_not_called_metal(self):
        hand = Hand()
        hand.visit(ROUND, seconds=0.3)
        self.assertFalse(hand.tumble.done)
        self.assertNotIn("metal", hand.tumble.note)
        hand.visit(ROUND, seconds=1.2)
        self.assertTrue(hand.tumble.done)
        np.testing.assert_allclose(hand.tumble.bias, BIAS, atol=2)

    def test_passing_something_magnetic_costs_time_and_not_accuracy(self):
        hand = Hand()
        hand.visit(ROUND[:8])
        hand.visit([ROUND[7], ROUND[7]], seconds=1, extra=lambda turn, time: np.array([60, 0, 0]))
        passed = hand.time
        hand.visit(ROUND * 2)
        self.assertTrue(hand.tumble.done)
        self.assertLess(hand.time - passed, 20)
        np.testing.assert_allclose(hand.tumble.bias, BIAS, atol=1)

    def test_a_room_that_is_never_quite_even_is_accepted_in_the_end(self):
        hand = Hand()

        def steel_frame(turn, time):
            return 18 * turn[:, 2] * turn[0, 2]
        hand.visit(ROUND * 2, extra=steel_frame)
        self.assertFalse(hand.tumble.done)
        hand.visit(ROUND * 4, extra=steel_frame)
        self.assertTrue(hand.tumble.done)
        np.testing.assert_allclose(hand.tumble.bias, BIAS, atol=4)


if __name__ == "__main__":
    unittest.main()
