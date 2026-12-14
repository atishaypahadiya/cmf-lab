import asyncio
import contextlib
import json
import unittest

import numpy as np
from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

import lab
import sonar

FPS = 60


def spectra(*moves, seed=0, floor=-118.0, carrier=-72.0, start=0.0, echo=-79.0):
    """(time, dB slice) frames for moves of (seconds, speed in m/s). Towards the phone is positive, 0 is still.

    A speed of "clap" is a loud noise across the whole band, "typing" a fainter one, and "hum" a noise seen on the
    real phone that pulses on one side of the tone only. Levels are those of the real phone at volume 5 of 16.
    """
    rng, t = np.random.default_rng(seed), start
    for seconds, speed in moves:
        for _ in range(round(seconds * FPS)):
            power = 10 ** (floor / 10) * rng.exponential(1, sonar.BINS)
            power += 10 ** (carrier / 10) * np.exp(-(sonar.OFFSETS / 11) ** 2)
            if speed == "clap":
                power *= 300
            elif speed == "typing":
                power += 10 ** -9.3 * rng.exponential(1, sonar.BINS) * (np.abs(sonar.OFFSETS) < 160)
            elif speed == "hum":
                for centre, level in ((-60, -90), (-140, -97)):
                    power += 10 ** (level / 10) * np.exp(-((sonar.OFFSETS - centre) / 15) ** 2)
            elif speed:
                # An arm and a palm move at different speeds, so the echo is a smear rather than a line.
                centre = 2 * speed * 19500 / 343
                power += 10 ** (echo / 10) * np.exp(-((sonar.OFFSETS - centre) / (12 + abs(centre) / 4)) ** 2)
            yield t, 10 * np.log10(power)
            t += 1 / FPS


def heard(*moves, idle=0.0, seed=0, level="low", echo=-79.0):
    doppler, recognizer = sonar.Doppler(), sonar.Recognizer(lambda: idle, sonar.SENSITIVITY[level])
    return [name for t, db in spectra((2, 0), *moves, (1.5, 0), seed=seed, echo=echo)
            for name in recognizer.feed(doppler.feed(t, db))]


WAVE = (0.18, 1.0), (0.03, 0), (0.18, -1.0)


class Gestures(unittest.TestCase):
    def check(self, expected, *moves, idle=0.0):
        for seed in range(10):
            with self.subTest(seed):
                self.assertEqual(heard(*moves, idle=idle, seed=seed), expected)

    def test_wave(self):
        self.check(["WAVE"], *WAVE)

    def test_double_wave_is_not_also_a_wave(self):
        self.check(["DOUBLE_WAVE"], *WAVE, (0.05, 0), *WAVE)

    def test_two_separate_waves(self):
        self.check(["WAVE", "WAVE"], *WAVE, (1.6, 0), *WAVE)

    def test_push(self):
        self.check(["PUSH"], (0.6, 0.6))

    def test_pull(self):
        self.check(["PULL"], (0.6, -0.6))

    def test_long_push_fires_once(self):
        self.check(["PUSH"], (2.5, 0.6))

    def test_retreat_when_the_mac_is_idle(self):
        self.check(["RETREAT"], (1.8, -1.2), idle=30)

    def test_walking_away_while_typing_is_not_a_retreat(self):
        self.assertNotIn("RETREAT", heard((1.8, -1.2), idle=1))

    def test_short_pull_while_idle_is_still_a_pull(self):
        self.check(["PULL"], (0.6, -0.6), idle=30)

    def test_walking_up_is_not_a_retreat(self):
        self.assertNotIn("RETREAT", heard((1.8, 1.2), idle=30))


class Rejections(unittest.TestCase):
    def check_nothing(self, *moves, **options):
        for seed in range(10):
            with self.subTest(seed):
                self.assertEqual(heard(*moves, seed=seed, **options), [])

    def test_silence(self):
        self.check_nothing((20, 0), idle=30)

    def test_clap(self):
        self.check_nothing((0.1, "clap"), (0.3, 0), (0.1, "clap"))

    def test_a_brief_approach(self):
        self.check_nothing((0.15, 0.8))

    def test_away_then_towards_is_not_a_wave(self):
        self.assertNotIn("WAVE", heard((0.18, -1.0), (0.03, 0), (0.18, 1.0)))

    def test_cooldown_after_a_gesture(self):
        self.check_nothing_more(heard((0.6, 0.6), (0.1, 0), (0.6, 0.6)))

    def check_nothing_more(self, names):
        self.assertEqual(names, ["PUSH"])

    def test_typing_desk_knocks_and_hum(self):
        noises = [(0.08, "typing"), (0.15, 0), (0.3, "typing"), (0.1, 0), (0.4, "hum"), (0.1, 0), (0.1, "hum"), (0.2, 0)]
        for level in ("low", "med"):
            with self.subTest(level):
                self.check_nothing(*noises * 8, level=level, idle=30)

    def test_typing_on_high(self):
        self.check_nothing(*((0.08, "typing"), (0.15, 0), (0.3, "typing"), (0.1, 0)) * 8, level="high", idle=30)

    def test_slow_drift(self):
        for level in sonar.SENSITIVITY:
            with self.subTest(level):
                self.check_nothing((1.5, 0.15), (0.2, 0), (1.5, -0.15), level=level, idle=30)

    def test_far_away_hands_count_only_on_high(self):
        for moves in ((*WAVE, (0.05, 0), *WAVE), ((0.6, 0.6),)):
            self.check_nothing(*moves, echo=-86.0)
            self.assertEqual(len(heard(*moves, echo=-86.0, level="high")), 1)

    def test_taking_the_hand_away_after_a_push_is_not_a_pull(self):
        self.check_nothing_more(heard((0.6, 0.6), (1.2, 0), (0.6, -0.6)))

    def test_bringing_the_hand_back_after_a_pull_is_not_a_push(self):
        self.assertEqual(heard((0.6, -0.6), (1.2, 0), (0.6, 0.6)), ["PULL"])

    def test_steady_new_noise_is_learned(self):
        doppler = sonar.Doppler()
        for t, db in spectra((2, 0)):
            doppler.feed(t, db)
        motions = [doppler.feed(t, db) for t, db in spectra((20, 0), floor=-110, start=2)]
        self.assertLess(max(m.up for m in motions[-60:]), sonar.STILL_DB)


def frame(t, hz, db):
    return np.concatenate([[hz, t], db]).astype("<f8").tobytes()


class Sessions(unittest.TestCase):
    def setUp(self):
        self.ran = []
        actions = {name: (name.lower(), lambda name=name: self.ran.append(name)) for name in sonar.ACTIONS}
        self.session = sonar.Session(actions, idle=lambda: 0)

    def play(self, *moves, start=0.0):
        return [reply for t, db in spectra(*moves, start=start)
                for reply in self.session.on_frame(frame(t, self.session.hz, db))]

    def fired(self, replies):
        for reply in replies:
            if reply["type"] == "gesture" and reply["fired"]:
                self.session.act(reply["name"])

    def test_dry_run_by_default(self):
        replies = self.play((2, 0), *WAVE, (1.5, 0))
        self.assertEqual([(r["name"], r["fired"]) for r in replies], [("WAVE", False)])
        self.fired(replies)
        self.assertEqual(self.ran, [])

    def test_nothing_fires_without_the_tone(self):
        # With the volume at zero, room noise moves the sidebands just like a hand does.
        for seed in range(5):
            with self.subTest(seed):
                self.setUp()
                moves = (2, 0), *WAVE, (1, 0), (0.6, 0.6), (1, 0)
                replies = [reply for t, db in spectra(*moves, seed=seed, carrier=-116.0, echo=-79.0)
                           for reply in self.session.on_frame(frame(t, self.session.hz, db))]
                self.assertEqual(replies, [])

    def test_turning_the_volume_down_stops_gestures(self):
        self.play((2, 0))
        quiet = [reply for t, db in spectra((1, 0), *WAVE, (1.5, 0), start=2.0, carrier=-116.0, echo=-79.0)
                 for reply in self.session.on_frame(frame(t, self.session.hz, db))]
        self.assertEqual(quiet, [])
        self.assertEqual([r["name"] for r in self.play((3, 0), *WAVE, (1.5, 0), start=10.0)], ["WAVE"])

    def test_reaching_for_the_volume_is_not_a_gesture(self):
        for seed in range(5):
            with self.subTest(seed):
                self.setUp()
                t, replies = 0.0, []
                steps = [(-116.0, [(1, 0)]), (-100.0, [(0.2, 0.3)]), (-86.0, [(0.2, 0.3)]), (-72.0, [*WAVE, (2, 0)])]
                for carrier, moves in steps:
                    for at, db in spectra(*moves, seed=seed, carrier=carrier, start=t):
                        replies += self.session.on_frame(frame(at, self.session.hz, db))
                        t = at + 1 / FPS
                self.assertEqual(replies, [])
                self.assertEqual([r["name"] for r in self.play(*WAVE, (1.5, 0), start=t)], ["WAVE"])

    def test_acts_when_armed(self):
        self.session.on_text('{"type": "arm", "on": true}')
        self.fired(self.play((2, 0), *WAVE, (1.5, 0)))
        self.assertEqual(self.ran, ["WAVE"])

    def test_a_gesture_without_an_action_never_fires(self):
        self.session = sonar.Session(idle=lambda: 0)
        self.session.on_text('{"type": "arm", "on": true}')
        replies = self.play((2, 0), *WAVE, (1.5, 0))
        self.assertEqual([(r["name"], r["action"], r["fired"]) for r in replies], [("WAVE", None, False)])

    def test_sensitivity_starts_low_and_can_be_changed(self):
        self.assertEqual(self.session.state()["sensitivity"], "low")
        far = (2, 0), (0.6, 0.6), (1.5, 0)
        self.assertEqual([reply for t, db in spectra(*far, echo=-86.0)
                          for reply in self.session.on_frame(frame(t, self.session.hz, db))], [])
        state, = self.session.on_text('{"type": "sensitivity", "level": "high"}')
        self.assertEqual(state["sensitivity"], "high")
        self.assertEqual([reply["name"] for t, db in spectra(*far, echo=-86.0, start=10)
                          for reply in self.session.on_frame(frame(t, self.session.hz, db))], ["PUSH"])
        for level in ('"max"', "null", "[]", "1"):
            self.assertEqual(self.session.on_text('{"type": "sensitivity", "level": %s}' % level), [])
        self.assertEqual(self.session.state()["sensitivity"], "high")

    def test_only_a_real_true_arms_it(self):
        for text in ('{"type": "arm", "on": 1}', '{"type": "arm"}', "nonsense", "[]", '{"type": "arm", "on": "true"}'):
            self.session.on_text(text)
            self.assertFalse(self.session.armed)

    def test_malformed_frames_are_ignored(self):
        for data in (b"", b"abc", frame(0, 19500, [1.0]), frame(float("nan"), 19500, [0.0] * sonar.BINS)):
            self.assertEqual(self.session.on_frame(data), [])

    def test_calibration_measures_each_frequency_and_picks_one(self):
        levels = {18500: -30, 19000: -32, 19500: -35, 20000: -36, 20500: -88}
        replies, t = self.session.on_text('{"type": "calibrate"}'), 0.0
        result = None
        while result is None and t < 10:
            self.assertFalse([r for r in replies if r["type"] == "gesture"])
            hz = self.session.hz
            level = levels[min(levels, key=lambda f: abs(f - hz))]
            _, db = next(spectra((0.05, 0), carrier=level, seed=int(t * 100)))
            replies = self.session.on_frame(frame(t, hz, db))
            result = next((r for r in replies if r["type"] == "calibration"), None)
            t += 1 / FPS
        self.assertEqual(len(result["rows"]), 5)
        self.assertLess(t, 5)
        self.assertEqual(round(result["hz"], -2), 20000)
        self.assertEqual(self.session.hz, result["hz"])
        self.assertAlmostEqual(result["rows"][0]["snr"], 88, delta=6)


class Choosing(unittest.TestCase):
    def pick(self, *snrs):
        rows = [{"hz": hz, "snr": snr} for hz, snr in zip(sonar.CANDIDATES, snrs)]
        return sonar.choose(rows)

    def test_highest_strong_frequency(self):
        self.assertEqual(self.pick(60, 60, 55, 52, 20), 20000)

    def test_not_one_much_weaker_than_the_best(self):
        self.assertEqual(self.pick(70, 68, 63, 35, 31), 19500)

    def test_the_weakest_is_not_picked_when_the_phone_is_turned_down(self):
        self.assertEqual(self.pick(51, 48, 43, 44, 40), 20000)

    def test_nothing_heard(self):
        self.assertIsNone(self.pick(3, 2, 4, 1, 0))


class Serving(unittest.TestCase):
    @contextlib.asynccontextmanager
    async def page(self, client, headers, secret="secret-token"):
        async with client.ws_connect("/ws", headers=headers) as socket:
            challenge = (await socket.receive_json())["challenge"]
            await socket.send_str(lab.proof(secret, challenge))
            yield socket

    def run_client(self, check):
        async def main():
            app = sonar.make_app("secret-token", sonar.ACTIONS)
            async with TestClient(TestServer(app)) as client:
                await check(client, {"Origin": f"http://localhost:{sonar.PORT}"})
        asyncio.run(main())

    def test_page_has_no_token(self):
        async def check(client, _):
            page = await (await client.get("/")).text()
            self.assertIn("Calibrate", page)
            for level in sonar.SENSITIVITY:
                self.assertIn(f'data-level="{level}"', page)
            self.assertNotIn("secret-token", page)
        self.run_client(check)

    def test_socket_needs_the_token_and_the_right_page(self):
        async def check(client, origin):
            for headers in ({"Origin": "https://evil.example"}, {}):
                with self.subTest(headers), self.assertRaises(WSServerHandshakeError) as caught:
                    await client.ws_connect("/ws", headers=headers)
                self.assertEqual(caught.exception.status, 403)
            async with self.page(client, origin, secret="wrong") as socket:
                await socket.receive()
                self.assertEqual(socket.close_code, lab.REFUSED)
        self.run_client(check)

    def test_a_stranger_does_not_disconnect_the_page(self):
        async def check(client, origin):
            async with self.page(client, origin) as socket:
                await socket.receive_json()
                async with self.page(client, origin, secret="wrong") as stranger:
                    await stranger.receive()
                await socket.send_str(json.dumps({"type": "arm", "on": True}))
                self.assertTrue((await socket.receive_json())["armed"])
        self.run_client(check)

    def test_a_fresh_address_is_the_right_page_too(self):
        async def check(client, _):
            origin = {"Origin": f"http://{lab.fresh_address(sonar.PORT)}"}
            async with self.page(client, origin) as socket:
                self.assertFalse((await socket.receive_json())["armed"])
        self.run_client(check)

    def test_reconnecting_goes_back_to_dry_run(self):
        async def check(client, origin):
            async with self.page(client, origin) as socket:
                self.assertFalse((await socket.receive_json())["armed"])
                await socket.send_str(json.dumps({"type": "arm", "on": True}))
                self.assertTrue((await socket.receive_json())["armed"])
            async with self.page(client, origin) as socket:
                self.assertFalse((await socket.receive_json())["armed"])
        self.run_client(check)


class Mappings(unittest.TestCase):
    def test_every_gesture_has_an_action(self):
        self.assertEqual(set(sonar.ACTIONS), {"WAVE", "DOUBLE_WAVE", "PUSH", "PULL", "RETREAT"})

    def test_a_single_wave_does_nothing(self):
        self.assertIsNone(sonar.ACTIONS["WAVE"])

    def test_idle_time_is_readable(self):
        self.assertGreaterEqual(sonar.mac_idle_seconds(), 0)


if __name__ == "__main__":
    unittest.main()
