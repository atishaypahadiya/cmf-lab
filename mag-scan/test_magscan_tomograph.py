import json
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation, Slerp

import field
import tracking
from test_magscan_tumble import ROUND, SECTORS
from test_magscan_tracking import BOARD, FACING, SHAPE, seen
from tomograph import Scanner

EARTH, BIAS = np.array([6.0, -41.0, 22.0]), np.array([-210.0, -130.0, -95.0])
MAGNET, MOMENT = np.array([20.0, -10.0, 560.0]), np.array([0.0, 0.0, 1.5e6])
CHIP = np.array([21.0, 57.0, field.CHIP_DEPTH_MM])


class World:
    """A phone with its own magnetism, waved in front of a camera that is late and has an unknown lens."""
    FOCAL, LAG, AHEAD = 1500.0, 0.06, Rotation.from_euler("y", 50, degrees=True) * Rotation.from_euler("x", -90, degrees=True)

    def __init__(self, scanner, magnet=True, hum=0.0):
        # Averaging would hide mains entirely, so a world with mains has a compass that is only late.
        self.smooths = not hum
        self.scanner, self.time, self.magnet, self.hum = scanner, 100.0, magnet, hum
        self.random, self._frame = np.random.default_rng(1), 0.0
        self.late, self.averaged = [], []
        self.frames, self.glitches, self.slip, self.blink = 0, (), np.zeros(3), False

    def field(self, chip, time):
        found = EARTH.copy()
        if self.magnet:
            found = found + field.dipole(chip - MAGNET, MOMENT)
        near = math.exp(-((np.linalg.norm(chip - MAGNET) / 60) ** 2))
        return found + np.array([self.hum * near * math.sqrt(2) * math.sin(2 * math.pi * 60 * time), 0, 0])

    def play(self, path, seconds, camera=True):
        """`path` gives (turn, tag's place) at each moment, from 0 to 1."""
        # Each path begins somewhere new, and a real phone would not have jumped there.
        start, self.averaged = self.time, []
        while self.time < start + seconds:
            self.time += 0.005
            turn, place = path((self.time - start) / seconds)
            turn = turn.as_matrix()
            self.scanner.turn(self.time, (self.AHEAD.inv() * Rotation.from_matrix(turn)).as_quat())
            if round(self.time / 0.005) % 4 == 0 and self.time > start + 0.2:
                reading = turn.T @ self.field(place + turn @ CHIP, self.time) + BIAS
                # The phone hands out an average of its last 0.16 s.
                self.averaged = [*self.averaged[-7:], reading + self.random.normal(0, 0.2, 3)]
                self.scanner.reading(self.time, np.mean(self.averaged, axis=0) if self.smooths else
                                     self.averaged[max(0, len(self.averaged) - 5)])
            if self.time >= self._frame:
                self._frame = self.time + 1 / 30
                self.frames += 1
                seems = place + (self.slip if self.frames in self.glitches else 0)
                # The tags show only while the screen faces the camera.
                hidden = not camera or turn[2, 2] > -0.3 or self.blink and self.frames % 12 < 5
                tags = {} if hidden else seen(turn, seems, self.FOCAL, 0.1, self.random)
                self.late.append((self.time + self.LAG, tags))
            while self.late and self.late[0][0] <= self.time:
                self.scanner.sight(*self.late.pop(0), SHAPE)


def tumble(u):
    lean = Rotation.from_euler("xyz", (50 * math.sin(19 * u), 45 * math.cos(14 * u), 40 * math.sin(9 * u)), degrees=True)
    return FACING * lean, np.array((0.0, 80.0, 450.0))


def every_way(u):
    """The screen pointed at each sector in turn, two metres from the desk."""
    def towards(sector):
        target = SECTORS[sector]
        turn, _ = Rotation.align_vectors([target], [[0, 0, 1]])
        return turn
    step, part = divmod(min(u, 0.9999) * (len(ROUND) - 1), 1)
    between = Slerp([0, 1], Rotation.concatenate([towards(ROUND[int(step)]), towards(ROUND[int(step) + 1])]))
    return between(min(1, part * 1.4)), np.array((0.0, 80.0, 2000.0))


def still(u):
    return FACING * Rotation.from_euler("x", 12, degrees=True), np.array((0.0, 80.0, 450.0))


def raster(u):
    lean = Rotation.from_euler("xy", (10 * math.sin(40 * u), 8 * math.cos(31 * u)), degrees=True)
    chip = MAGNET + (70 * math.sin(2 * math.pi * 9 * u), 140 * u - 70, -30)
    turn = FACING * lean
    return turn, chip - turn.as_matrix() @ CHIP


class Scanning(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.saved = Path(self.folder.name) / "calibration.json"

    def scanner(self, **known):
        if known:
            self.saved.write_text(json.dumps(known))
        return Scanner(self.saved, BOARD)

    def ready(self, magnet=True, hum=0.0):
        scanner = self.scanner(offset=CHIP[:2].tolist())
        world = World(scanner, magnet=False, hum=hum)
        world.play(tumble, 8)
        scanner.command("calibrate")
        self.assertEqual(scanner.phase, "tumble")
        world.play(every_way, 18, camera=False)
        self.assertEqual(scanner.phase, "hold")
        world.play(still, 3)
        self.assertEqual(scanner.phase, "scan")
        world.magnet = magnet
        return scanner, world

    def test_learns_the_phone_the_lens_and_the_delay(self):
        scanner, _ = self.ready()
        np.testing.assert_allclose(scanner.bias, BIAS, atol=0.5)
        np.testing.assert_allclose(scanner.earth, EARTH, atol=1)
        self.assertAlmostEqual(scanner.lag, World.LAG, delta=0.011)
        self.assertAlmostEqual(scanner.focal(SHAPE), World.FOCAL, delta=40)
        again = Scanner(self.saved, BOARD)
        np.testing.assert_allclose(again.bias, scanner.bias)

    def test_step_one_needs_no_camera(self):
        scanner = self.scanner()
        world = World(scanner, magnet=False)
        scanner.command("calibrate")
        world.play(every_way, 18, camera=False)
        self.assertEqual(scanner.phase, "hold")
        self.assertEqual(scanner.state(world.time)["hold"], {"progress": 0.0, "quick": False, "why": "Show the tag to the camera"})
        world.play(still, 3)
        self.assertEqual(scanner.phase, "scan")

    def test_the_screen_is_followed_live_during_step_one(self):
        scanner = self.scanner()
        world = World(scanner, magnet=False)
        scanner.command("calibrate")
        world.play(lambda u: every_way(u / 4), 4.5, camera=False)
        # Kept so that a step that will not finish can be looked into.
        with np.load(self.saved.with_name("last-tumble.npz")) as last:
            self.assertEqual(last["readings"].shape[1:], (3,))
            self.assertEqual(last["turns"].shape, (len(last["times"]), 3, 3))
        state = scanner.state(world.time)
        self.assertIsNone(state["hold"])
        self.assertEqual(len(state["tumble"]["turn"]), 9)
        self.assertGreater(state["tumble"]["progress"], 0.1)
        self.assertTrue(state["note"].startswith("Point the screen "))

    def test_quick_tare_uses_the_saved_phone_magnetism(self):
        scanner = self.scanner(bias=BIAS.tolist())
        world = World(scanner, magnet=False)
        scanner.command("tare")
        self.assertEqual(scanner.phase, "hold")
        world.play(still, 1.5)
        self.assertTrue(0.2 < scanner.state(world.time)["hold"]["progress"] < 0.9)
        world.play(still, 1.5)
        self.assertEqual(scanner.phase, "scan")
        np.testing.assert_allclose(scanner.earth, EARTH, atol=1)

    def test_quick_tare_without_one_works_at_that_angle_and_says_so(self):
        scanner = self.scanner(offset=CHIP[:2].tolist())
        world = World(scanner, magnet=False)
        scanner.command("tare")
        world.play(still, 3)
        self.assertEqual(scanner.phase, "scan")
        self.assertIn("same angle", scanner.note)
        world.play(still, 2)
        self.assertLess(scanner.grid.peak(), 2)
        self.assertNotIn("bias", json.loads(self.saved.read_text()) if self.saved.exists() else {})
        # Tilting without the calibration does show false fields, but tens of µT rather than hundreds.
        world.play(raster, 4)
        self.assertLess(scanner.grid.peak(), 30)

    def test_escape_leaves_any_step_as_it_was(self):
        scanner, world = self.ready()
        bias, earth = scanner.bias, scanner.earth
        for name in ("calibrate", "tare", "magnet"):
            scanner.command(name)
            self.assertNotEqual(scanner.phase, "scan")
            world.play(raster, 0.5)
            scanner.command("cancel")
            self.assertEqual((scanner.phase, scanner.note), ("scan", ""))
        np.testing.assert_array_equal(scanner.bias, bias)
        np.testing.assert_array_equal(scanner.earth, earth)
        scanner.command("cancel")
        self.assertEqual(scanner.phase, "scan")
        fresh = Scanner(Path(self.folder.name) / "none.json", BOARD)
        fresh.command("calibrate")
        fresh.command("cancel")
        self.assertEqual(fresh.phase, "idle")

    def test_escape_between_the_steps_drops_the_old_background(self):
        scanner, world = self.ready()
        scanner.command("calibrate")
        world.magnet = False
        world.play(every_way, 18, camera=False)
        self.assertEqual(scanner.phase, "hold")
        scanner.command("cancel")
        self.assertEqual(scanner.phase, "idle")

    def test_zeroing_after_the_gyroscope_has_slipped(self):
        def aside(u):
            return FACING * Rotation.from_euler("xy", (20, 25 + 2 * u), degrees=True), np.array((150.0, 60.0, 500.0))
        for slip in (40, 115, -80, 170):
            scanner, world = self.ready(magnet=False)
            world.AHEAD = world.AHEAD * Rotation.from_euler("z", slip, degrees=True)
            scanner.command("tare")
            world.play(aside, 5)
            self.assertEqual(scanner.phase, "scan")
            np.testing.assert_allclose(scanner.earth, EARTH, atol=2)

    def test_reports_how_far_the_tag_is(self):
        scanner = self.scanner()
        tags = seen((FACING * Rotation.from_euler("x", 12, degrees=True)).as_matrix(), np.array((0, 0, 450.0)),
                    tracking.TYPICAL_FOCAL * SHAPE[1])
        self.assertAlmostEqual(scanner.sight(1.0, tags, SHAPE), 45, delta=1)
        self.assertIsNone(scanner.sight(1.1, {}, SHAPE))

    def test_a_tag_seen_dead_square_asks_for_a_lean(self):
        scanner = self.scanner(bias=BIAS.tolist())
        world = World(scanner, magnet=False)
        scanner.command("tare")
        world.play(lambda u: (FACING, np.array((0.0, 0.0, 900.0))), 1)
        state = scanner.state(world.time)
        self.assertTrue(state["locked"] or state["hold"]["why"] == "Lean the phone back a little")

    def test_waving_and_tilting_in_free_air_shows_nothing(self):
        scanner, world = self.ready(magnet=False)
        world.play(raster, 10)
        self.assertGreater(scanner.grid.samples, 400)
        self.assertLess(scanner.grid.peak(), 3)

    def test_puts_a_magnet_where_it_is(self):
        scanner, world = self.ready()
        world.play(raster, 20)
        rows = scanner.grid.rows()
        strongest = max(rows, key=lambda row: row[4])
        place = scanner.grid.centre(strongest[:3])
        self.assertLess(math.hypot(place[0] - MAGNET[0], place[1] - MAGNET[1]), 8)
        self.assertAlmostEqual(place[2], MAGNET[2] - 30, delta=8)
        # The magnet's north faces the chair, so on the camera's side the field points towards the chair too.
        self.assertGreater(strongest[7], 0.9 * strongest[4])

    def test_mains_shows_only_near_the_wire(self):
        scanner, world = self.ready(magnet=False, hum=6.0)
        world.play(raster, 25)
        rows = [row for row in scanner.grid.rows() if row[8]]
        near = [row[8] for row in rows if np.linalg.norm(scanner.grid.centre(row[:3]) - MAGNET) < 35]
        self.assertGreater(np.mean(near), 2)
        self.assertLess(scanner.grid.peak(), 14)

    def reach(self, scanner):
        places = np.array([row[:3] for row in scanner.grid.rows()]) * scanner.grid.size
        return places.min(0), places.max(0)

    def test_a_single_wrong_picture_leaves_no_trace(self):
        scanner, world = self.ready(magnet=False)
        start = world.frames
        world.glitches, world.slip = {start + n for n in (20, 55, 56 + 30, 140)}, np.array((60.0, 0, 110.0))
        world.play(raster, 6)
        self.assertGreater(scanner.grid.samples, 230)
        low, high = self.reach(scanner)
        self.assertLess(high[2], MAGNET[2] + 10)
        self.assertLess(scanner.grid.peak(), 3)

    def test_a_wrong_picture_straight_after_losing_the_tag_leaves_no_trace(self):
        scanner, world = self.ready(magnet=False)
        world.play(raster, 2)
        world.play(raster, 1, camera=False)
        world.glitches, world.slip = {world.frames + 1}, np.array((0, 0, 400.0))
        world.play(raster, 2)
        self.assertLess(self.reach(scanner)[1][2], MAGNET[2] + 10)

    def test_a_real_move_out_of_sight_is_picked_up_again(self):
        scanner, world = self.ready(magnet=False)
        world.play(raster, 2)

        def elsewhere(u):
            turn, place = raster(u)
            return turn, place + (0, 0, 300)
        world.play(elsewhere, 2)
        self.assertTrue(scanner.state(world.time)["locked"])
        self.assertGreater(self.reach(scanner)[1][2], MAGNET[2] + 250)

    def test_the_phone_is_followed_while_paused_and_before_zeroing(self):
        scanner = self.scanner()
        world = World(scanner, magnet=False)
        world.play(still, 1)
        self.assertEqual(scanner.phase, "idle")
        np.testing.assert_allclose(scanner.state(world.time)["pose"]["place"], (0, 80, 450), atol=60)
        scanner.command("pause")
        world.play(raster, 1)
        self.assertIsNotNone(scanner.state(world.time)["pose"])

    def test_a_short_blink_loses_nothing(self):
        scanner, world = self.ready(magnet=False)
        world.play(raster, 1)
        before = scanner.grid.samples
        world.blink = True
        world.play(raster, 3)
        self.assertGreater(scanner.grid.samples - before, 120)

    def test_pause_clear_and_losing_the_tag(self):
        scanner, world = self.ready()
        world.play(raster, 2)
        scanner.command("pause")
        before = scanner.grid.samples
        world.play(raster, 1)
        self.assertEqual(scanner.grid.samples, before)
        scanner.command("pause")
        world.play(raster, 1)
        self.assertGreater(scanner.grid.samples, before)
        self.assertTrue(scanner.state(world.time)["locked"])
        world.play(raster, 1, camera=False)
        lost = scanner.grid.samples
        world.play(raster, 1, camera=False)
        self.assertEqual(scanner.grid.samples, lost)
        self.assertFalse(scanner.state(world.time)["locked"])
        scanner.command("clear")
        self.assertEqual((scanner.grid.samples, scanner.grid.rows()), (0, []))

    def test_zero_waits_until_the_phone_is_still(self):
        scanner, world = self.ready(magnet=False)
        scanner.command("tare")
        world.play(raster, 4)
        self.assertEqual(scanner.phase, "hold")
        world.play(still, 3)
        self.assertEqual(scanner.phase, "scan")

    def test_finds_the_chip_with_a_magnet(self):
        scanner, world = self.ready()
        scanner.command("magnet")

        def sweep(u):
            turn = FACING * Rotation.from_euler("zxy", (90 * u, 8 * math.sin(9 * u), 8 * math.cos(7 * u)), degrees=True)
            chip = MAGNET + (50 * math.sin(14 * u), 45 * math.cos(11 * u), -35)
            return turn, chip - turn.as_matrix() @ CHIP
        world.play(sweep, 10)
        self.assertEqual(scanner.phase, "scan")
        self.assertIn("Chip found", scanner.note)
        np.testing.assert_allclose(scanner.offset, CHIP[:2], atol=4)
        np.testing.assert_allclose(json.loads(self.saved.read_text())["offset"], scanner.offset)

    def test_finds_the_chip_from_two_straight_passes_as_the_guide_shows(self):
        scanner, world = self.ready()
        scanner.command("magnet")

        def passes(u):
            quarter = min(1, max(0, (u - 0.4) / 0.2))
            along = u / 0.4 if u < 0.4 else (1 - u) / 0.4 if u > 0.6 else 1
            turn = FACING * Rotation.from_euler("zxy", (90 * quarter, 14 + 3 * math.sin(8 * u), 3 * math.cos(9 * u)),
                                                degrees=True)
            chip = MAGNET + (140 * along - 70, 4 * math.sin(6 * u), -25)
            return turn, chip - turn.as_matrix() @ CHIP
        world.play(passes, 10)
        world.play(still, 8)
        self.assertEqual(scanner.phase, "scan")
        self.assertIn("Chip found", scanner.note)
        np.testing.assert_allclose(scanner.offset, CHIP[:2], atol=6)

    def test_a_new_connection_forgets_which_way_was_ahead(self):
        scanner, world = self.ready()
        world.play(raster, 1)
        scanner.connected({"chip": "x"})
        world.AHEAD = Rotation.from_euler("y", -120, degrees=True) * world.AHEAD
        world.magnet = False
        scanner.command("clear")
        world.play(raster, 6)
        self.assertGreater(scanner.grid.samples, 100)
        self.assertLess(scanner.grid.peak(), 4)

    def test_saves_both_files(self):
        scanner, world = self.ready()
        world.play(raster, 5)
        names = scanner.export(Path(self.folder.name) / "scans")
        saved, cloud = names
        data = json.loads(saved.read_text())
        self.assertEqual(len(data["cells"]), len(scanner.grid.rows()))
        np.testing.assert_allclose(data["earth_ut"], scanner.earth, atol=1e-3)
        head, body = cloud.read_text().split("end_header\n")
        self.assertIn(f"element vertex {len(data['cells'])}\n", head)
        self.assertEqual(len(body.splitlines()), len(data["cells"]))
        self.assertEqual(len(body.splitlines()[0].split()), head.count("property"))

    def test_nothing_to_save_yet(self):
        scanner = self.scanner()
        self.assertIsNone(scanner.export(Path(self.folder.name)))
        self.assertEqual(scanner.note, "Nothing scanned yet")


if __name__ == "__main__":
    unittest.main()
