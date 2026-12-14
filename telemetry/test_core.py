import json
import math
import unittest

import yaml

import core

UNKNOWN = 2147483647


def satellite(**changes):
    return {"constellation": "GPS", "svid": 12, "azimuth_deg": 90.0, "elevation_deg": 45.0, "cn0_dbhz": 38.5,
            "carrier_freq_hz": 1575420030.0, "used_in_fix": True} | changes


def packet(**changes):
    return {
        "sent_ms": 5000,
        "fix": {"lat": 37.7749987, "lon": -122.4194627, "altitude": 16.34, "speed": 1.5, "bearing": 271.0,
                "accuracy_m": 4.04, "utc_timestamp": 1797193023707, "provider": "gps"},
        "satellites": [satellite()],
        "rf": {"wifi": {"rssi_dbm": -52, "link_mbps": 866, "freq_mhz": 5180, "bssid": "aa:bb:cc:dd:ee:ff"},
               "cell": {"type": "NR", "rsrp_dbm": -95, "rsrq_db": -11, "sinr_db": 14, "band": "n78", "pci": 120}},
    } | changes


def parse(**changes):
    return core.parse_packet(json.dumps(packet(**changes)))


class Parsing(unittest.TestCase):
    def test_keeps_the_reported_values(self):
        parsed = parse()
        self.assertEqual(parsed["fix"]["lat"], 37.7749987)
        self.assertEqual(parsed["fix"]["utc_timestamp"], "2026-12-13T20:17:03Z")
        self.assertEqual(parsed["rf"]["wifi"]["rssi_dbm"], -52)
        self.assertEqual(parsed["rf"]["cell"]["band"], "n78")
        self.assertEqual(parsed["satellites"][0]["svid"], 12)

    def test_android_placeholders_for_unknown_become_none(self):
        parsed = parse(rf={"wifi": {"rssi_dbm": -127, "link_mbps": -1, "freq_mhz": -1, "bssid": "02:00:00:00:00:00"},
                           "cell": {"type": "LTE", "rsrp_dbm": UNKNOWN, "rsrq_db": -9, "sinr_db": UNKNOWN,
                                    "band": None, "pci": UNKNOWN}})
        self.assertEqual(parsed["rf"]["wifi"], dict.fromkeys(("rssi_dbm", "link_mbps", "freq_mhz", "bssid")))
        self.assertEqual(parsed["rf"]["cell"], {"type": "LTE", "rsrp_dbm": None, "rsrq_db": -9, "sinr_db": None,
                                                "band": None, "pci": None})

    def test_missing_sections_are_allowed(self):
        parsed = core.parse_packet('{"sent_ms": 1}')
        self.assertIsNone(parsed["fix"])
        self.assertEqual(parsed["satellites"], [])
        self.assertEqual(parsed["rf"], {"wifi": None, "cell": None})

    def test_rejects_anything_that_is_not_a_packet(self):
        for text in ("", "{", "[]", "null", '{"fix": 3}', '{"satellites": {}}', '{"rf": []}',
                     '{"fix": {"lat": 91, "lon": 0}}', '{"fix": {"lat": 1}}', '{"fix": {"lat": NaN, "lon": 0}}'):
            with self.subTest(text), self.assertRaises(core.PacketError):
                core.parse_packet(text)

    def test_drops_only_the_satellite_that_is_broken(self):
        parsed = parse(satellites=[satellite(svid=None), satellite(azimuth_deg="x"), 7, satellite(svid=3)])
        self.assertEqual([s["svid"] for s in parsed["satellites"]], [3])

    def test_names_the_signal_from_its_frequency(self):
        cases = {("GPS", 1575.42): "L1", ("GPS", 1176.45): "L5", ("GLONASS", 1598.06): "G1", ("GLONASS", 1605.4): "G1",
                 ("Galileo", 1575.42): "E1", ("Galileo", 1176.45): "E5a", ("BeiDou", 1561.098): "B1I",
                 ("BeiDou", 1575.42): "B1C", ("BeiDou", 1176.45): "B2a", ("QZSS", 1176.45): "L5",
                 ("NavIC", 1176.45): "L5", ("GPS", 1400.0): None}
        for (constellation, mhz), signal in cases.items():
            with self.subTest(constellation=constellation, mhz=mhz):
                parsed = parse(satellites=[satellite(constellation=constellation, carrier_freq_hz=mhz * 1e6)])
                self.assertEqual(parsed["satellites"][0]["signal"], signal)
        self.assertIsNone(parse(satellites=[satellite(carrier_freq_hz=None)])["satellites"][0]["signal"])


class Projection(unittest.TestCase):
    def assertPoint(self, azimuth, elevation, x, y):
        point = core.project(azimuth, elevation)
        self.assertAlmostEqual(point[0], x)
        self.assertAlmostEqual(point[1], y)

    def test_compass_points_on_the_horizon_with_north_up(self):
        self.assertPoint(0.001, 0, 0.001 * math.pi / 180, -1)
        self.assertPoint(90, 0, 1, 0)
        self.assertPoint(180, 0, 0, 1)
        self.assertPoint(270, 0, -1, 0)
        self.assertPoint(360, 0, 0, -1)

    def test_overhead_is_the_centre_whatever_the_azimuth(self):
        for azimuth in (0, 45, 200):
            self.assertPoint(azimuth, 90, 0, 0)

    def test_distance_from_the_centre_is_linear_in_elevation(self):
        for elevation, radius in ((60, 1 / 3), (45, 0.5), (30, 2 / 3)):
            self.assertPoint(90, elevation, radius, 0)

    def test_diagonal(self):
        self.assertPoint(45, 0, math.sqrt(0.5), -math.sqrt(0.5))

    def test_satellites_without_a_place_in_the_sky(self):
        self.assertIsNone(core.project(None, 10))
        self.assertIsNone(core.project(10, None))
        self.assertIsNone(core.project(10, -1))
        self.assertIsNone(core.project(10, 91))
        # Android reports exactly 0, 0 until it knows the orbit.
        self.assertIsNone(core.project(0, 0))

    def test_every_parsed_satellite_carries_its_point(self):
        satellites = parse(satellites=[satellite(), satellite(azimuth_deg=0, elevation_deg=0)])["satellites"]
        self.assertAlmostEqual(satellites[0]["x"], 0.5)
        self.assertAlmostEqual(satellites[0]["y"], 0)
        self.assertIsNone(satellites[1]["x"])


class Stamp(unittest.TestCase):
    def test_fields(self):
        self.assertEqual(core.make_stamp(parse()), {
            "timestamp": "2026-12-13T20:17:03Z", "lat": 37.774999, "lon": -122.419463, "altitude_m": 16.3,
            "accuracy_m": 4.0, "satellites_used": 1, "satellites_tracked": 1, "source": "gps"})

    def test_counts_a_satellite_once_even_on_two_frequencies(self):
        stamp = core.make_stamp(parse(satellites=[
            satellite(), satellite(carrier_freq_hz=1176450000.0),
            satellite(constellation="Galileo"),
            satellite(svid=5, used_in_fix=False),
            satellite(svid=6, used_in_fix=False, cn0_dbhz=0)]))
        self.assertEqual((stamp["satellites_used"], stamp["satellites_tracked"]), (2, 3))

    def test_no_fix_is_no_stamp(self):
        with self.assertRaises(core.PacketError):
            core.make_stamp(parse(fix=None))

    def test_markdown_is_exact(self):
        self.assertEqual(core.to_markdown(core.make_stamp(parse())), (
            "---\n"
            "timestamp: 2026-12-13T20:17:03Z\n"
            "coordinates: [37.774999, -122.419463]\n"
            "altitude_m: 16.3\n"
            "accuracy_m: 4.0\n"
            "satellites: 1\n"
            "source: gps\n"
            "---\n"))

    def test_markdown_with_unknowns_is_still_valid_frontmatter(self):
        fix = {"lat": 0.00000012, "lon": 5, "utc_timestamp": 1797193023707}
        block = core.to_markdown(core.make_stamp(parse(fix=fix, satellites=[])))
        data = yaml.safe_load(block.strip("-\n"))
        self.assertEqual(data["coordinates"], [0.0, 5.0])
        self.assertIsNone(data["altitude_m"])
        self.assertEqual(data["satellites"], 0)


class Jitter(unittest.TestCase):
    def test_steady_delivery_has_none(self):
        jitter = core.Jitter()
        self.assertIsNone(jitter.add(0, 1000))
        for second in range(1, 20):
            self.assertEqual(jitter.add(second * 1000, 1000 + second * 1000), 0)

    def test_a_clock_offset_or_slow_timer_does_not_count(self):
        jitter = core.Jitter()
        jitter.add(0, 99000)
        self.assertEqual(jitter.add(1400, 100400), 0)

    def test_late_packets_raise_it_by_a_sixteenth_of_the_change(self):
        jitter = core.Jitter()
        jitter.add(0, 0)
        self.assertEqual(jitter.add(1000, 1032), 2)
        self.assertEqual(jitter.add(2000, 2032), 2 - 2 / 16)

    def test_a_phone_restart_starts_over(self):
        jitter = core.Jitter()
        jitter.add(90000, 0)
        jitter.add(91000, 1050)
        self.assertIsNone(jitter.add(500, 2000))


class Merging(unittest.TestCase):
    def line(self, name):
        return json.dumps({"id": name} | packet())

    def test_adds_only_new_stamps_in_order(self):
        have = self.line("a") + "\n"
        added = core.new_stamps(have, "\n".join(map(self.line, "abc")) + "\n")
        self.assertEqual([json.loads(line)["id"] for line in added], ["b", "c"])

    def test_skips_a_half_written_last_line_and_repeats(self):
        added = core.new_stamps("", self.line("a") + "\n" + self.line("a") + "\n" + self.line("b")[:40])
        self.assertEqual([json.loads(line)["id"] for line in added], ["a"])

    def test_skips_lines_without_an_id(self):
        self.assertEqual(core.new_stamps("", json.dumps(packet()) + "\n"), [])


if __name__ == "__main__":
    unittest.main()
