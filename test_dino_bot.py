import dataclasses
import random
import struct
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

import dino_bot
import live
from phone import PhoneError
from test_phone import input_window

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def scene(name):
    """A whole phone screen with the saved strip of the game in place."""
    strip = Image.open(FIXTURES / name).convert("RGB")
    screen = Image.new("RGB", (1080, 2400), strip.getpixel((300, 20)))
    screen.paste(strip, (0, 800))
    return screen


class Reading(unittest.TestCase):
    def check_run(self, image):
        view = dino_bot.read(image)
        self.assertFalse(view.over)
        self.assertTrue(view.grounded)
        self.assertEqual([(round(o.left, -1), round(o.right, -1)) for o in view.obstacles], [(590, 690)])
        self.assertTrue(all(o.blocks_path for o in view.obstacles))

    def test_dark_theme(self):
        self.check_run(scene("dino_run.webp"))

    def test_light_theme_ignores_outlined_clouds(self):
        view = dino_bot.read(scene("dino_light.webp"))
        self.assertTrue(view.grounded)
        self.assertEqual([(o.right, o.blocks_path) for o in view.obstacles], [(312, True)])

    def test_colour_change(self):
        # The background fades between the two themes while everything drawn on it keeps its colour.
        image = scene("dino_run.webp")
        dark = image.getpixel((300, 820))
        for shade, readable in ((90, True), (165, False), (235, True)):
            with self.subTest(shade):
                pixels = np.asarray(image).copy()
                pixels[(abs(pixels.astype(int) - dark) < 8).all(2)] = shade
                view = dino_bot.read(Image.fromarray(pixels))
                self.assertEqual(view.obstacles is not None, readable)
                if readable:
                    self.assertEqual(len(view.obstacles), 1)

    def test_game_over(self):
        self.assertTrue(dino_bot.read(scene("dino_over.webp")).over)

    def test_landing_in_a_duck(self):
        view = dino_bot.read(scene("dino_duck.webp"))
        self.assertEqual((view.grounded, view.ducking), (False, True))
        for name in ("dino_run.webp", "dino_light.webp"):
            self.assertFalse(dino_bot.read(scene(name)).ducking)

    def test_dino_in_the_air(self):
        image = scene("dino_run.webp")
        ground = image.getpixel((300, 820))
        image.paste(ground, (75, 1090, 205, 1210))
        image.paste(ground, (75, 1218, 205, 1240))
        self.assertFalse(dino_bot.read(image).grounded)

    def test_high_bird_is_not_in_the_way(self):
        image = scene("dino_run.webp")
        image.paste((171, 171, 171), (800, 985, 920, 1080))
        self.assertEqual([o.blocks_path for o in dino_bot.read(image).obstacles], [True, False])

    def test_other_screens(self):
        for colour in ("black", "white", (40, 90, 200)):
            self.assertIsNone(dino_bot.read(Image.new("RGB", (1080, 2400), colour)))


class FakeLink:
    def __init__(self, window):
        self.window, self.sent = window, []

    def windows(self, max_age):
        return input_window(self.window, "[0,0][1080,2400]")

    def tap_all(self, points):
        self.sent.append("tap")

    def key(self, action, code):
        self.sent.append("key")


class Guarding(unittest.TestCase):
    def phone(self, window):
        phone = dino_bot.DinoPhone(serial="fake")
        phone.link = FakeLink(window)
        return phone

    def test_presses_reach_the_game(self):
        phone = self.phone(dino_bot.BROWSER_WINDOW)
        phone.press("jump")
        phone.press("drop")
        self.assertEqual(phone.link.sent, ["tap", "key"])

    def test_nothing_is_sent_to_any_other_app(self):
        for window in ("com.nothing.launcher/com.android.searchlauncher.SearchLauncher", "StatusBar",
                       "com.whatsapp/com.whatsapp.Main"):
            for action in ("jump", "drop", "restart"):
                with self.subTest(window=window, action=action):
                    phone = self.phone(window)
                    with self.assertRaises(PhoneError):
                        phone.press(action)
                    self.assertEqual(phone.link.sent, [])

    def test_nothing_is_sent_when_the_game_is_not_on_screen(self):
        phone = self.phone(dino_bot.BROWSER_WINDOW)
        game, other = scene("dino_run.webp"), Image.new("RGB", (1080, 2400))
        phone.link.next_frame = lambda after, timeout: (after + 1, other if after else game)
        with self.assertRaisesRegex(PhoneError, "not on screen"):
            dino_bot.play(phone)
        self.assertEqual(phone.link.sent, [])


class KeyMessage(unittest.TestCase):
    def test_matches_scrcpy_wire_format(self):
        self.assertEqual(live.key_message(live.DOWN, 20), struct.pack(">BBiii", 0, 0, 20, 0, 0))


class Simulation:
    """The game's own rules, seen through a video link and controlled through a touch link."""

    UNIT, TOUCH, VIDEO = 3.04, 0.035, 0.03
    RISE = 2 * dino_bot.JUMP_HEIGHT / dino_bot.RISE_TIME
    PULL = RISE / dino_bot.RISE_TIME

    def __init__(self, seed, speed):
        self.rng, self.speed, self.time = random.Random(seed), speed, 0.0
        self.obstacles, self.height, self.climb = [], 0.0, 0.0
        self.airborne = self.dropping = self.dead = False
        self.inputs, self.views = [], []

    def spawn(self):
        last = self.obstacles[-1] if self.obstacles else None
        if last and last[0] + last[1] + last[3] > dino_bot.RIGHT_EDGE:
            return
        kind = self.rng.choice(["small", "large", "bird"] if self.speed > 8.5 else ["small", "large"])
        count = self.rng.randint(1, 3) if self.speed > (4 if kind == "small" else 7) and kind != "bird" else 1
        width, top, least = {"small": (17, 1135, 120), "large": (25, 1089, 120),
                             "bird": (46, self.rng.choice([1130, 980]), 150)}[kind]
        gap = width * count * self.speed + least * 0.6
        self.obstacles.append([dino_bot.RIGHT_EDGE, width * count * self.UNIT, top,
                               self.rng.uniform(gap, gap * 1.5) * self.UNIT])

    def step(self, dt):
        self.time += dt
        self.speed = min(13, self.speed + 0.001 * dt * 60)
        for obstacle in self.obstacles:
            obstacle[0] -= self.speed * 60 * self.UNIT * dt
        self.obstacles = [o for o in self.obstacles if o[0] + o[1] > 0]
        self.spawn()
        while self.inputs and self.inputs[0][0] <= self.time:
            action = self.inputs.pop(0)[1]
            if action == "jump" and not self.airborne and not self.dropping:
                self.airborne, self.climb = True, self.RISE
            elif action == "drop" and self.airborne:
                self.dropping, self.climb = True, -60 * self.UNIT
            elif action == "release":
                self.dropping = False
        if self.airborne:
            self.climb -= self.PULL * dt
            self.height += self.climb * dt * (3 if self.dropping else 1)
            if self.height <= 0:
                self.airborne, self.height, self.climb = False, 0.0, 0.0
        for left, width, top, _ in self.obstacles:
            # The game ignores the outer few pixels of each sprite.
            overlaps = left + 8 < dino_bot.DINO_RIGHT - 12 and left + width - 8 > dino_bot.DINO_LEFT + 12
            if overlaps and top > 1000 and 1234 - self.height > top + 12:
                self.dead = True

    def view(self):
        seen = [dino_bot.Obstacle(max(left, dino_bot.ZONE_LEFT), min(left + width, dino_bot.RIGHT_EDGE), top,
                                  1195 if top > 1000 else 1080)
                for left, width, top, _ in self.obstacles
                if left < dino_bot.RIGHT_EDGE - 6 and left + width > dino_bot.ZONE_LEFT + 6]
        ducking = self.dropping and not self.airborne
        return dino_bot.View(False, not self.airborne and not ducking, seen, ducking)

    def act(self, pilot, view):
        for action in pilot.decide(self.time, view):
            arrives = self.time + self.TOUCH + (self.rng.uniform(0, self.slow) if self.rng.random() < 0.15 else 0)
            self.inputs.append((max(arrives, self.inputs[-1][0] if self.inputs else 0), action))

    def play(self, seconds, blind=(), late=0.0, slow=0.0):
        self.slow = slow
        decided, last = 1e9, None
        pilot, frame = dino_bot.Pilot(self.speed * 60 * self.UNIT), 0.0
        while self.time < seconds and not self.dead:
            self.step(1 / 240)
            if self.time >= frame:
                frame = self.time + self.rng.choice([0.016, 0.016, 0.018, 0.033])
                view = self.view()
                if any(start <= self.time < end for start, end in blind):
                    view = dino_bot.View(False, None, None)
                # Wi-Fi holds some frames back, and the ones behind them wait their turn.
                arrives = self.time + self.VIDEO + (self.rng.uniform(0, late) if self.rng.random() < 0.3 else 0)
                self.views.append((max(arrives, self.views[-1][0] if self.views else 0), view))
            view = None
            while self.views and self.views[0][0] <= self.time:
                decided, view = self.time, self.views.pop(0)[1]
                last = view
                self.act(pilot, view)
            if view is None and 0.015 < self.time - decided < 0.25:
                decided = self.time
                self.act(pilot, dataclasses.replace(last, obstacles=None))
        return self.time


class Piloting(unittest.TestCase):
    def survivors(self, speed, seconds, **options):
        return sum(Simulation(seed, speed).play(seconds, **options) >= seconds for seed in range(20))

    def test_starting_speed(self):
        self.assertEqual(self.survivors(4.1, 60), 20)

    def test_middle_speed(self):
        self.assertEqual(self.survivors(8, 60), 20)

    def test_top_speed(self):
        self.assertGreaterEqual(self.survivors(13, 60), 18)

    def test_late_frames(self):
        for speed in (5.7, 9, 12):
            with self.subTest(speed):
                self.assertGreaterEqual(self.survivors(speed, 60, late=0.07), 18)

    def test_late_touches(self):
        for speed in (5.7, 9, 13):
            with self.subTest(speed):
                self.assertGreaterEqual(self.survivors(speed, 60, late=0.05, slow=0.06), 18)

    def test_speed_estimate_stays_steady_when_frames_are_late(self):
        sim, pilot, rng = Simulation(1, 5.7), dino_bot.Pilot(5.7 * 60 * 3.04), random.Random(1)
        worst = 0
        for frame in range(2400):
            sim.step(1 / 60)
            sim.dead = False
            pilot.decide(sim.time + rng.choice([0, 0, 0.01, 0.06]), sim.view())
            worst = max(worst, abs(pilot.speed / (sim.speed * 60 * 3.04) - 1))
        self.assertLess(worst, 0.06)

    def test_half_a_second_without_readable_frames(self):
        self.assertGreaterEqual(self.survivors(6, 40, blind=[(10, 10.4), (25, 25.4)]), 18)


if __name__ == "__main__":
    unittest.main()
