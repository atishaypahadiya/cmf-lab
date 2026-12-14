#!/usr/bin/env python3
"""Rebuild sat_catalog.json. Satellite numbers get reassigned, so run this every few months.

An entry is kept only if IGS and a second source agree on which spacecraft it is.
SBAS is not in the IGS file, so it comes from CelesTrak alone.
"""

import csv
import html
import io
import json
import re
import urllib.request
from datetime import date

from catalog import FILE, HIGH_KM, NOMINAL_KM

SOURCES = {
    "igs": "https://files.igs.org/pub/station/general/igs_satellite_metadata.snx",
    "gps": "https://www.navcen.uscg.gov/gps-constellation",
    "galileo": "https://www.gsc-europa.eu/system-service-status/constellation-information",
    "glonass": "https://glonass-iac.ru/glonass/sostavOG/sostavOG_json.php?lang=en&sort=point",
    "satcat": "https://celestrak.org/satcat/records.php?GROUP=gnss&FORMAT=csv",
    "sbas": "https://celestrak.org/satcat/records.php?GROUP=sbas&FORMAT=csv",
}
PREFIX = {"G": "GPS", "E": "Galileo", "R": "GLONASS", "C": "BeiDou"}
BLOCKS = [("GPS-IIIA", "Block III"), ("GPS-IIF", "Block IIF"), ("GPS-IIR-M", "Block IIR-M"), ("GPS-IIR", "Block IIR"),
          ("GAL-1", "Galileo IOV"), ("GAL-2", "Galileo FOC"),
          ("GLO-K2", "GLONASS-K2"), ("GLO-K1", "GLONASS-K"), ("GLO-M", "GLONASS-M"),
          ("BDS-3M", "BeiDou-3 MEO"), ("BDS-3I", "BeiDou-3 IGSO"), ("BDS-3G", "BeiDou-3 GEO"),
          ("BDS-2M", "BeiDou-2 MEO"), ("BDS-2I", "BeiDou-2 IGSO"), ("BDS-2G", "BeiDou-2 GEO")]
# A raised geostationary satellite is retired; a stretched orbit has no single altitude.
MAX_STRETCH_KM, MAX_OFFSET_KM = 1500, 300


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; catalog-builder)"})
    with urllib.request.urlopen(request, timeout=60) as reply:
        return reply.read().decode(errors="replace")


def _section(text, name):
    return re.search(rf"^\+{name}\s*\n(.*?)^-{name}", text, re.M | re.S)[1].splitlines()


def read_igs(text):
    craft = {}
    for line in _section(text, "SATELLITE/IDENTIFIER"):
        found = re.match(r" ([A-Z]\d{3}) (\S+)\s+(\d+) (\S+)\s+Launched (\d{4})[-\d]*;? *(.*?)\s*$", line)
        if found:
            svn, cospar, norad, block, year, note = found.groups()
            craft[svn] = {"svn": svn, "cospar": cospar, "norad": int(norad), "block": block, "year": int(year),
                          "note": note}
    current = {}
    for line in _section(text, "SATELLITE/PRN"):
        found = re.match(r" ([A-Z]\d{3}) \S+ 0000:000:00000 ([A-Z]\d\d)", line)
        if found and found[1] in craft:
            # Two open entries for one number mean the file is ahead of or behind a swap.
            current[found[2]] = None if found[2] in current else craft[found[1]]
    return {number: one for number, one in current.items() if one}


def confirm(igs, second):
    kept = {number: one for number, one in igs.items()
            if second.get(number, set()) & {one["svn"], one["norad"], one["note"]}}
    return kept, sorted(set(igs) - set(kept))


def altitude(nominal, extremes):
    if extremes is None:
        return None
    apogee, perigee = extremes
    ok = apogee - perigee < MAX_STRETCH_KM and abs((apogee + perigee) / 2 - nominal) < MAX_OFFSET_KM
    return nominal if ok else None


def table(page):
    for row in re.findall(r"<tr.*?</tr>", page, re.S):
        yield [html.unescape(re.sub(r"<[^>]+>|\s+", " ", cell)).strip()
               for cell in re.findall(r"<t[dh].*?</t[dh]>", row, re.S)]


def second_sources(pages, satcat):
    """Number to what that source calls the spacecraft: its serial, catalogue number or name."""
    second = {}
    for row in table(pages["gps"]):
        if len(row) > 5 and row[2].isdigit() and row[3].isdigit():
            second[f"G{int(row[3]):02}"] = {f"G{int(row[2]):03}"}
    for row in table(pages["galileo"]):
        if len(row) > 5 and re.fullmatch(r"GSAT0\d{3}", row[0]):
            second[row[1]] = {f"E{row[0][5:]}"}
    for group in json.loads(pages["glonass"]):
        for one in group.get("data", []):
            # Spares are listed too, beyond the 24 slots that satellites broadcast as their number.
            if one["point"].isdigit() and int(one["point"]) <= 24:
                second[f"R{int(one['point']):02}"] = {f"COSMOS {one['COSMOS']}", int(one["NORAD"] or 0)}
    for norad, row in satcat.items():
        found = re.search(r"\((C\d\d)\)", row["OBJECT_NAME"])
        if found:
            second[found[1]] = {norad}
    return second


def display_name(number, one, row):
    if number[0] == "G":
        return f"SVN {int(one['svn'][1:])}"
    if number[0] == "E":
        return f"GSAT0{one['svn'][1:]}"
    return readable(re.sub(r"\s*\(C\d\d\)", "", row["OBJECT_NAME"]))


def readable(name):
    keep = {"GSAT", "IGSO", "BEIDOU"}
    return re.sub(r"[A-Z]{4,}", lambda word: word[0] if word[0] in keep else word[0].capitalize(), name).replace(
        "BEIDOU", "BeiDou")


def build(pages):
    satcat = {int(row["NORAD_CAT_ID"]): row for row in csv.DictReader(io.StringIO(pages["satcat"]))}
    extremes = {norad: (int(row["APOGEE"]), int(row["PERIGEE"])) for norad, row in satcat.items() if row["APOGEE"]}
    kept, dropped = confirm(read_igs(pages["igs"]), second_sources(pages, satcat))
    satellites = {name: {} for name in (*PREFIX.values(), "SBAS")}
    for number, one in sorted(kept.items()):
        block = next((label for start, label in BLOCKS if one["block"].startswith(start)), None)
        # The catalogue's own launch date has to agree as well.
        row = satcat.get(one["norad"])
        if number[0] not in PREFIX or not block or not row or row["LAUNCH_DATE"][:4] != str(one["year"]):
            dropped.append(number)
            continue
        constellation = PREFIX[number[0]]
        nominal = NOMINAL_KM[constellation] if "GEO" not in block and "IGSO" not in block else HIGH_KM
        satellites[constellation][str(int(number[1:]))] = {
            "name": display_name(number, one, row), "block": block, "launched": one["year"],
            "altitude_km": altitude(nominal, extremes.get(one["norad"]))}
    for row in csv.DictReader(io.StringIO(pages["sbas"])):
        found = re.fullmatch(r"(.+?) \((\w+)/PRN (\d+)\)", row["OBJECT_NAME"])
        height = altitude(HIGH_KM, (int(row["APOGEE"]), int(row["PERIGEE"])))
        if found and found[2] != "QZSS" and height:
            satellites["SBAS"][found[3]] = {"name": readable(found[1]), "block": found[2], "launched": int(row["LAUNCH_DATE"][:4]),
                                            "altitude_km": height}
    return satellites, sorted(dropped)


def main():
    satellites, dropped = build({name: fetch(url) for name, url in SOURCES.items()})
    FILE.write_text(json.dumps({"checked": date.today().isoformat(), "sources": list(SOURCES.values()),
                                "satellites": satellites}, indent=1) + "\n")
    print({name: len(entries) for name, entries in satellites.items()})
    print("Left out, not confirmed by two sources:", " ".join(dropped) or "none")


if __name__ == "__main__":
    main()
