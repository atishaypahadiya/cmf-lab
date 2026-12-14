#!/usr/bin/env python3
"""Name the place nearest a coordinate, from a file on this Mac.

Run once to download the list. Place data: GeoNames (geonames.org), CC BY 4.0.
"""

import functools
import io
import math
import urllib.request
import zipfile
from pathlib import Path

FILE = Path(__file__).resolve().parent / "places.tsv"
SOURCE = "https://download.geonames.org/export/dump"
TOO_FAR_KM = 60
KM_PER_DEGREE = 111.2


@functools.cache
def _places():
    # An entry without a place name is better than no entry.
    if not FILE.exists():
        return []
    rows = (line.rstrip("\n").split("\t") for line in open(FILE, encoding="utf-8"))
    return [(float(lat), float(lon), float(reach), name) for lat, lon, reach, name in rows]


def near(lat, lon):
    """A name such as "Chicago, IL" or "Paris, France", or None far from anywhere."""
    best = None
    narrowing = math.cos(math.radians(lat))
    for place_lat, place_lon, reach, name in _places():
        north = (place_lat - lat) * KM_PER_DEGREE
        if abs(north) > TOO_FAR_KM:
            continue
        east = ((place_lon - lon + 180) % 360 - 180) * KM_PER_DEGREE * narrowing
        distance = math.hypot(north, east)
        if distance <= TOO_FAR_KM and (best is None or distance / reach < best[0]):
            best = distance / reach, name
    return best and best[1]


def reach_km(population):
    # A big city's centre is far from its edges, so distance alone would name a suburb instead.
    return min(20, max(1, math.sqrt(population) / 50))


def build():
    def fetch(name):
        with urllib.request.urlopen(f"{SOURCE}/{name}") as reply:
            return reply.read()

    countries = dict((row[0], row[4]) for row in (line.split("\t") for line in fetch("countryInfo.txt").decode()
                                                  .splitlines() if line and not line.startswith("#")))
    with zipfile.ZipFile(io.BytesIO(fetch("cities1000.zip"))) as archive:
        lines = archive.read("cities1000.txt").decode().splitlines()
    kept = 0
    with open(FILE, "w", encoding="utf-8") as out:
        for row in (line.split("\t") for line in lines):
            name, lat, lon, kind, country, state, population = (row[i] for i in (1, 4, 5, 7, 8, 10, 14))
            # Districts and abandoned places are not where someone would say they were.
            if kind in ("PPLX", "PPLH", "PPLQ", "PPLW"):
                continue
            region = state if country == "US" else countries.get(country, country)
            print(lat, lon, f"{reach_km(int(population)):.2f}", f"{name}, {region}", sep="\t", file=out)
            kept += 1
    return kept


if __name__ == "__main__":
    print(f"{build()} places")
