"""Made-up data for the demos, the same on every run. Nothing here was measured by anyone's phone."""

import math

import numpy as np

# A public landmark: the middle of San Francisco, as most atlases give it.
LAT, LON, ALTITUDE = 37.7749, -122.4194, 16.0
START = 1797200405  # 2026-12-13 14:20:05 in San Francisco
EARTH_KM, MU, SPIN = 6371.0, 398600.4418, 7.2921159e-5

# Planes, tilt in degrees and height in km of each constellation, and how many of its satellites to show.
ORBITS = {
    "GPS": (6, 55.0, 20180, 10), "GLONASS": (3, 64.8, 19130, 6), "Galileo": (3, 56.0, 23222, 7),
    "BeiDou": (3, 55.0, 21528, 5),
}
NUMBERS = {"GPS": range(1, 33), "GLONASS": range(1, 25), "BeiDou": range(19, 43),
           "Galileo": [n for n in range(1, 37) if n not in (14, 17, 18, 20, 22, 24, 35)]}
PARKED = {133: -129.0, 135: -125.0}
BANDS = {"GPS": (1575.42, 1176.45), "GLONASS": (1602.0,), "Galileo": (1575.42, 1176.45), "BeiDou": (1561.098, 1176.45),
         "SBAS": (1575.42,)}


def _look(x, y, z):
    """Azimuth and elevation in degrees of a point in space, in km from the Earth's middle."""
    lat, lon = math.radians(LAT), math.radians(LON)
    up = np.array([math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)])
    east = np.array([-math.sin(lon), math.cos(lon), 0])
    north = np.cross(up, east)
    away = np.array([x, y, z]) - EARTH_KM * up
    return (math.degrees(math.atan2(away @ east, away @ north)) % 360,
            math.degrees(math.asin(away @ up / np.linalg.norm(away))))


def _orbiting(name, number, seconds):
    planes, tilt, height, _ = ORBITS[name]
    order = list(NUMBERS[name]).index(number)
    plane, seat = order % planes, order // planes
    radius, tilt = EARTH_KM + height, math.radians(tilt)
    along = 2 * math.pi * (seat / math.ceil(len(NUMBERS[name]) / planes) + plane * 0.137) + math.sqrt(MU / radius ** 3) * seconds
    node = 2 * math.pi * plane / planes + len(name) * 0.7 - SPIN * seconds
    flat = radius * math.cos(along), radius * math.sin(along) * math.cos(tilt)
    return _look(flat[0] * math.cos(node) - flat[1] * math.sin(node), flat[0] * math.sin(node) + flat[1] * math.cos(node),
                 radius * math.sin(along) * math.sin(tilt))


def _parked(longitude):
    angle, radius = math.radians(longitude), EARTH_KM + 35786
    return _look(radius * math.cos(angle), radius * math.sin(angle), 0)


def _far_apart(one, other):
    """Distance between two places on the plot, as a share of its radius."""
    def spot(azimuth, elevation):
        return (90 - elevation) / 90 * np.array([math.sin(math.radians(azimuth)), math.cos(math.radians(azimuth))])
    return np.linalg.norm(spot(*one) - spot(*other))


def _choose():
    chosen = [("SBAS", number) for number in PARKED]
    places = [_parked(longitude) for longitude in PARKED.values()]
    for name, (*_, count) in ORBITS.items():
        free = {number: _orbiting(name, number, 0) for number in NUMBERS[name]}
        free = {number: place for number, place in free.items() if place[1] > 6}
        for _ in range(min(count, len(free))):
            number = max(free, key=lambda n: min(_far_apart(free[n], other) for other in places))
            places.append(free.pop(number))
            chosen.append((name, number))
    return chosen


SKY = _choose()


def packet(seconds):
    """One packet as the phone app sends it, `seconds` into the demo."""
    satellites = []
    for name, number in SKY:
        azimuth, elevation = _parked(PARKED[number]) if name == "SBAS" else _orbiting(name, number, seconds)
        for band, mhz in enumerate(BANDS[name]):
            own = number * 1.7 + band * 2.1 + len(name)
            flicker = 1.1 * math.sin(seconds * 1.9 + own) + 0.7 * math.sin(seconds * 3.1 + 2 * own)
            strength = 24 + 22 * math.sin(math.radians(max(5, elevation))) ** 0.7 + 2.5 * math.sin(own) - 3 * band + flicker
            satellites.append({
                "constellation": name, "svid": number, "azimuth_deg": azimuth, "elevation_deg": elevation,
                "cn0_dbhz": round(strength, 1), "carrier_freq_hz": mhz * 1e6,
                "used_in_fix": name != "SBAS" and elevation > 14})
    return {
        "sent_ms": seconds * 1000.0,
        "fix": {"lat": LAT, "lon": LON, "altitude": ALTITUDE, "speed": 0.0, "bearing": None,
                "accuracy_m": round(3.4 + 0.3 * math.sin(seconds * 0.8), 1), "utc_timestamp": int((START + seconds) * 1000),
                "provider": "gps"},
        "satellites": satellites,
        # The access point is an address set aside for documentation, by RFC 7042.
        "rf": {"wifi": {"rssi_dbm": round(-51 + 3 * math.sin(seconds / 7) + 1.5 * math.sin(seconds / 2.3)), "link_mbps": 1201,
                        "freq_mhz": 5180, "bssid": "00:00:5e:00:53:01", "standard": "Wi-Fi 6"},
               "cell": {"type": "5G NR", "rsrp_dbm": -89, "rsrq_db": -11, "sinr_db": 17, "band": "n41", "pci": 101}},
    }


def jitter(seconds):
    return 4.2 + 2.1 * math.sin(seconds / 5) + 1.3 * math.sin(seconds / 1.7)
