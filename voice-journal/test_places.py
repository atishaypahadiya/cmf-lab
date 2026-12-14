import socket
import unittest
from unittest import mock

import places

downloaded = unittest.skipUnless(places.FILE.exists(), "run `python3 voice-journal/places.py` to download the place names")


class Near(unittest.TestCase):
    def setUp(self):
        offline = mock.patch.object(socket, "socket", side_effect=AssertionError("used the network"))
        offline.start()
        self.addCleanup(offline.stop)

    @downloaded
    def test_cities(self):
        for (lat, lon), wanted in {
            (37.7749, -122.4194): "San Francisco, CA",
            (41.8781, -87.6298): "Chicago, IL",
            (40.7580, -73.9855): "Manhattan, NY",
            (35.6895, 139.6917): "Tokyo, Japan",
            (51.5074, -0.1278): "London, United Kingdom",
        }.items():
            self.assertEqual(places.near(lat, lon), wanted)

    @downloaded
    def test_a_small_place_beside_a_big_one_does_not_hide_the_city(self):
        # Griffith Observatory, which Glendale is closer to.
        self.assertEqual(places.near(34.1184, -118.3004), "Los Angeles, CA")

    def test_across_the_date_line(self):
        with mock.patch.object(places, "_places", return_value=[(-16.8, -179.95, 5.0, "Taveuni, Fiji")]):
            self.assertEqual(places.near(-16.8, 179.95), "Taveuni, Fiji")

    @downloaded
    def test_the_open_sea_has_no_name(self):
        self.assertIsNone(places.near(0.0, -30.0))

    def test_before_the_list_is_downloaded_nowhere_has_a_name(self):
        places._places.cache_clear()
        self.addCleanup(places._places.cache_clear)
        with mock.patch.object(places, "FILE", places.FILE.with_name("missing.tsv")):
            self.assertIsNone(places.near(37.7749, -122.4194))


if __name__ == "__main__":
    unittest.main()
