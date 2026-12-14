import json
import math
import unittest

import build_catalog
import catalog
import core
import telemetry
from test_core import packet, satellite


class Distance(unittest.TestCase):
    def test_overhead_is_the_altitude_itself(self):
        self.assertAlmostEqual(core.slant_range_km(90, 20180), 20180, places=6)

    def test_horizon_is_the_tangent_line(self):
        self.assertAlmostEqual(core.slant_range_km(0, 20180), math.sqrt((6371 + 20180) ** 2 - 6371 ** 2), places=6)

    def test_a_worked_example(self):
        # sin 30 = 1/2: sqrt(3185.5^2 + 2*6371*20180 + 20180^2) - 3185.5
        self.assertAlmostEqual(core.slant_range_km(30, 20180), 22785.9, places=1)

    def test_matches_the_triangle_between_receiver_satellite_and_earths_centre(self):
        for elevation in range(0, 91, 10):
            d = core.slant_range_km(elevation, 19130)
            side = math.sqrt(6371 ** 2 + d ** 2 + 2 * 6371 * d * math.sin(math.radians(elevation)))
            self.assertAlmostEqual(side, 6371 + 19130, places=5)

    def test_travel_time(self):
        self.assertAlmostEqual(core.travel_ms(299.792458), 1)
        self.assertAlmostEqual(core.travel_ms(21480), 71.65, places=2)

    def test_unknowns_stay_unknown(self):
        self.assertIsNone(core.slant_range_km(None, 20180))
        self.assertIsNone(core.slant_range_km(45, None))
        self.assertIsNone(core.slant_range_km(-2, 20180))
        self.assertIsNone(core.travel_ms(None))


class Lookup(unittest.TestCase):
    ENTRY = {"name": "SVN 74", "block": "Block III", "launched": 2018, "altitude_km": 20180}

    def setUp(self):
        self.catalog = catalog.Catalog({"GPS": {"4": self.ENTRY}})

    def test_known_spacecraft(self):
        self.assertEqual(self.catalog.find("GPS", 4), self.ENTRY)

    def test_unconfirmed_falls_back_without_inventing_a_launch(self):
        self.assertEqual(self.catalog.find("GPS", 33),
                         {"name": None, "block": None, "launched": None, "altitude_km": 20180})
        self.assertEqual(self.catalog.find("Galileo", 4)["altitude_km"], 23222)

    def test_beidou_reserves_some_numbers_for_high_orbits(self):
        self.assertEqual([self.catalog.find("BeiDou", n)["altitude_km"] for n in (5, 59, 63, 43)],
                         [35786, 35786, 35786, 21528])

    def test_unknown_constellation_has_no_altitude(self):
        self.assertIsNone(self.catalog.find("Unknown", 1)["altitude_km"])

    def test_a_missing_file_is_only_a_fallback(self):
        self.assertIsNone(catalog.load("/nonexistent.json").find("GPS", 4)["name"])

    def test_packets_carry_the_craft_and_its_distance(self):
        parsed = core.parse_packet(json.dumps(packet(satellites=[satellite(svid=4, elevation_deg=30)])))
        sent = telemetry.describe(parsed, None, self.catalog)["satellites"][0]
        self.assertEqual((sent["name"], sent["block"], sent["launched"]), ("SVN 74", "Block III", 2018))
        self.assertEqual((sent["range_km"], sent["travel_ms"]), (22786, 76.0))

    def test_no_distance_until_the_phone_knows_where_it_is(self):
        parsed = core.parse_packet(json.dumps(packet(satellites=[satellite(svid=4, azimuth_deg=0, elevation_deg=0)])))
        self.assertIsNone(telemetry.describe(parsed, None, self.catalog)["satellites"][0]["range_km"])


class Building(unittest.TestCase):
    IGS = ("+SATELLITE/IDENTIFIER    \n"
           " G074 2018-109A  43873 GPS-IIIA        Launched 2018-12-23; NAVSTAR 77\n"
           " G075 2019-056A  44506 GPS-IIIA        Launched 2019-08-22; NAVSTAR 78\n"
           "-SATELLITE/IDENTIFIER\n"
           "+SATELLITE/PRN     \n"
           " G036 2018:001:00000 2018:365:00000 G04 \n"
           " G074 2019:009:00000 0000:000:00000 G04 \n"
           " G075 2019:300:00000 0000:000:00000 G18 \n"
           "-SATELLITE/PRN\n")

    def test_reads_only_current_assignments(self):
        self.assertEqual(build_catalog.read_igs(self.IGS.replace("\n", "\r\n"))["G04"],
                         {"svn": "G074", "cospar": "2018-109A", "norad": 43873, "block": "GPS-IIIA", "year": 2018,
                          "note": "NAVSTAR 77"})

    def test_keeps_only_what_a_second_source_confirms(self):
        igs = build_catalog.read_igs(self.IGS)
        kept, dropped = build_catalog.confirm(igs, {"G04": {"G074"}, "G18": {"G099"}})
        self.assertEqual((list(kept), dropped), (["G04"], ["G18"]))

    def test_glonass_matches_by_name_because_the_catalogue_numbers_have_typos(self):
        igs = {"R19": {"svn": "R807", "norad": 54031, "note": "COSMOS 2559"}}
        feed = '[{"name": "OG", "data": [{"point": "19", "NORAD": "53031", "COSMOS": "2559"}]}]'
        second = build_catalog.second_sources({"gps": "", "galileo": "", "glonass": feed}, {})
        self.assertEqual(build_catalog.confirm(igs, second)[1], [])

    def test_an_eccentric_orbit_gets_no_single_altitude(self):
        self.assertEqual(build_catalog.altitude(23222, (23241, 23203)), 23222)
        self.assertEqual(build_catalog.altitude(20180, (20751, 19615)), 20180)
        self.assertIsNone(build_catalog.altitude(23222, (26352, 16847)))
        self.assertIsNone(build_catalog.altitude(23222, None))


class Shipped(unittest.TestCase):
    """The catalog in the folder, checked against facts that do not change."""

    def setUp(self):
        self.catalog = catalog.load()

    def test_numbers_are_in_range_and_entries_complete(self):
        limits = {"GPS": (1, 32), "Galileo": (1, 36), "GLONASS": (1, 24), "BeiDou": (1, 63), "SBAS": (120, 158)}
        for constellation, (low, high) in limits.items():
            entries = self.catalog.entries[constellation]
            self.assertTrue(entries, constellation)
            for svid, entry in entries.items():
                self.assertTrue(low <= int(svid) <= high, (constellation, svid))
                self.assertTrue(entry["name"] and entry["block"] and 1995 < entry["launched"] < 2030, entry)

    def test_the_first_galileo_and_the_stranded_pair(self):
        self.assertEqual(self.catalog.find("Galileo", 11)["name"], "GSAT0101")
        self.assertIsNone(self.catalog.find("Galileo", 14)["altitude_km"])
        self.assertIsNone(self.catalog.find("Galileo", 18)["altitude_km"])


if __name__ == "__main__":
    unittest.main()
