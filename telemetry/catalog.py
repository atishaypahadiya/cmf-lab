"""Which spacecraft is behind each satellite number, from sat_catalog.json (made by build_catalog.py)."""

import json
from pathlib import Path

FILE = Path(__file__).resolve().parent / "sat_catalog.json"
# QZSS and NavIC are left out: their orbits differ too much for one figure.
HIGH_KM = 35786
NOMINAL_KM = {"GPS": 20180, "GLONASS": 19130, "Galileo": 23222, "BeiDou": 21528, "SBAS": HIGH_KM}
# Reserved for geostationary satellites by the BeiDou signal specification.
BEIDOU_HIGH = {*range(1, 6), *range(59, 64)}


class Catalog:
    def __init__(self, entries):
        self.entries = entries

    def find(self, constellation, svid):
        altitude = HIGH_KM if constellation == "BeiDou" and svid in BEIDOU_HIGH else NOMINAL_KM.get(constellation)
        unconfirmed = {"name": None, "block": None, "launched": None, "altitude_km": altitude}
        return self.entries.get(constellation, {}).get(str(svid), unconfirmed)


def load(path=FILE):
    try:
        return Catalog(json.loads(Path(path).read_text())["satellites"])
    except (OSError, ValueError, KeyError):
        return Catalog({})
