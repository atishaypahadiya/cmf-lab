"""Pure functions for telemetry packets, location stamps and the sky plot."""

import json
import math
from datetime import UTC, datetime

INT_MAX = 2147483647
NO_BSSID = "02:00:00:00:00:00"
EARTH_KM = 6371
LIGHT_KM_PER_MS = 299.792458

# Centre frequency in MHz, half-width and name. GLONASS spreads its satellites over many channels.
SIGNALS = {
    "GPS": [(1575.42, 1, "L1"), (1227.6, 1, "L2"), (1176.45, 1, "L5")],
    "QZSS": [(1575.42, 1, "L1"), (1227.6, 1, "L2"), (1176.45, 1, "L5")],
    "SBAS": [(1575.42, 1, "L1"), (1176.45, 1, "L5")],
    "Galileo": [(1575.42, 1, "E1"), (1207.14, 1, "E5b"), (1176.45, 1, "E5a"), (1278.75, 1, "E6")],
    "BeiDou": [(1561.098, 1, "B1I"), (1575.42, 1, "B1C"), (1176.45, 1, "B2a"), (1207.14, 1, "B2b"),
               (1268.52, 1, "B3I")],
    "GLONASS": [(1602, 5, "G1"), (1246, 5, "G2")],
    "NavIC": [(1176.45, 1, "L5"), (1575.42, 1, "L1"), (2492.028, 1, "S")],
}


class PacketError(ValueError):
    """A packet that cannot be used."""


def _number(value):
    """The value if it is a real measurement. Android sends INT_MAX and NaN for unknown."""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value != INT_MAX
    return value if ok else None


def _object(value, what):
    if value is not None and not isinstance(value, dict):
        raise PacketError(f"{what} is not an object")
    return value


def _utc(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fix(raw):
    if raw is None:
        return None
    fix = {key: _number(raw.get(key)) for key in
           ("lat", "lon", "altitude", "speed", "bearing", "accuracy_m", "utc_timestamp")}
    if None in (fix["lat"], fix["lon"], fix["utc_timestamp"]) or abs(fix["lat"]) > 90 or abs(fix["lon"]) > 180:
        raise PacketError("fix has no usable position")
    try:
        fix["utc_timestamp"] = _utc(fix["utc_timestamp"])
    except (OverflowError, ValueError, OSError):
        raise PacketError("fix has no usable time")
    return fix | {"provider": raw.get("provider")}


def signal_name(constellation, carrier_freq_hz):
    if carrier_freq_hz is None:
        return None
    mhz = carrier_freq_hz / 1e6
    return next((name for centre, width, name in SIGNALS.get(constellation, []) if abs(mhz - centre) <= width), None)


def project(azimuth_deg, elevation_deg):
    """Sky position as (x, y) in a unit circle: overhead at the centre, horizon on the edge, north up, y down."""
    if azimuth_deg is None or elevation_deg is None or not 0 <= elevation_deg <= 90:
        return None
    if azimuth_deg == 0 and elevation_deg == 0:
        return None
    radius = (90 - elevation_deg) / 90
    angle = math.radians(azimuth_deg)
    return radius * math.sin(angle), -radius * math.cos(angle)


def _satellite(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("constellation"), str) or not isinstance(raw.get("svid"), int):
        return None
    numbers = {key: _number(raw.get(key)) for key in ("azimuth_deg", "elevation_deg", "cn0_dbhz", "carrier_freq_hz")}
    if None in (numbers["azimuth_deg"], numbers["elevation_deg"], numbers["cn0_dbhz"]):
        return None
    x, y = project(numbers["azimuth_deg"], numbers["elevation_deg"]) or (None, None)
    return {"constellation": raw["constellation"], "svid": raw["svid"], **numbers,
            "used_in_fix": raw.get("used_in_fix") is True,
            "signal": signal_name(raw["constellation"], numbers["carrier_freq_hz"]), "x": x, "y": y}


def _wifi(raw):
    if raw is None:
        return None
    rssi, link, freq = (_number(raw.get(key)) for key in ("rssi_dbm", "link_mbps", "freq_mhz"))
    bssid = raw.get("bssid")
    return raw | {
        "rssi_dbm": rssi if rssi is not None and rssi > -127 else None,
        "link_mbps": link if link is not None and link > 0 else None,
        "freq_mhz": freq if freq is not None and freq > 0 else None,
        "bssid": bssid if bssid != NO_BSSID else None,
    }


def _cell(raw):
    return raw and {key: None if value == INT_MAX else value for key, value in raw.items()}


def parse_packet(text):
    try:
        raw = json.loads(text)
    except ValueError as error:
        raise PacketError(f"not JSON: {error}")
    if not isinstance(raw, dict):
        raise PacketError("not an object")
    satellites = raw.get("satellites") or []
    if not isinstance(raw.get("satellites", []), (list, type(None))):
        raise PacketError("satellites is not a list")
    rf = raw.get("rf")
    if rf is not None and not isinstance(rf, dict):
        raise PacketError("rf is not an object")
    rf = rf or {}
    return {
        "sent_ms": _number(raw.get("sent_ms")),
        "fix": _fix(_object(raw.get("fix"), "fix")),
        "satellites": [satellite for satellite in map(_satellite, satellites) if satellite],
        "rf": {"wifi": _wifi(_object(rf.get("wifi"), "wifi")), "cell": _cell(_object(rf.get("cell"), "cell"))},
    }


def _count(satellites):
    """Satellites rather than signals: one heard on L1 and L5 is listed twice."""
    return len({(satellite["constellation"], satellite["svid"]) for satellite in satellites})


def make_stamp(packet):
    fix = packet["fix"]
    if fix is None:
        raise PacketError("no position yet")

    def rounded(value, digits):
        return None if value is None else round(float(value), digits)

    return {
        "timestamp": fix["utc_timestamp"],
        "lat": rounded(fix["lat"], 6),
        "lon": rounded(fix["lon"], 6),
        "altitude_m": rounded(fix["altitude"], 1),
        "accuracy_m": rounded(fix["accuracy_m"], 1),
        "satellites_used": _count(s for s in packet["satellites"] if s["used_in_fix"]),
        "satellites_tracked": _count(s for s in packet["satellites"] if s["cn0_dbhz"] > 0),
        "source": fix["provider"],
    }


def to_markdown(stamp):
    def text(value):
        return "null" if value is None else value

    return (f"---\n"
            f"timestamp: {stamp['timestamp']}\n"
            f"coordinates: [{stamp['lat']:.6f}, {stamp['lon']:.6f}]\n"
            f"altitude_m: {text(stamp['altitude_m'])}\n"
            f"accuracy_m: {text(stamp['accuracy_m'])}\n"
            f"satellites: {stamp['satellites_used']}\n"
            f"source: {text(stamp['source'])}\n"
            f"---\n")


class Jitter:
    """Delivery jitter in ms, as RFC 3550 defines it: unaffected by clock offset or by when packets were sent."""

    def __init__(self):
        self._last = self._value = None

    def add(self, sent_ms, received_ms):
        if self._last and sent_ms > self._last[0]:
            change = abs((received_ms - self._last[1]) - (sent_ms - self._last[0]))
            self._value = (self._value or 0) + (change - (self._value or 0)) / 16
        else:
            self._value = None
        self._last = sent_ms, received_ms
        return self._value


def _stamp_id(line):
    try:
        raw = json.loads(line)
    except ValueError:
        return None
    return raw.get("id") if isinstance(raw, dict) else None


def new_stamps(have, incoming):
    """Lines of `incoming` whose id is not in `have`."""
    seen = {_stamp_id(line) for line in have.splitlines()}
    added = []
    for line in incoming.splitlines():
        name = _stamp_id(line)
        if name and name not in seen:
            seen.add(name)
            added.append(line)
    return added


def slant_range_km(elevation_deg, altitude_km):
    """Distance to a satellite seen at that elevation, for a circular orbit around a round Earth."""
    if elevation_deg is None or altitude_km is None or not 0 <= elevation_deg <= 90:
        return None
    up = EARTH_KM * math.sin(math.radians(elevation_deg))
    return math.sqrt(up ** 2 + 2 * EARTH_KM * altitude_km + altitude_km ** 2) - up


def travel_ms(distance_km):
    return None if distance_km is None else distance_km / LIGHT_KM_PER_MS
