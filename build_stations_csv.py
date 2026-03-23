#!/usr/bin/env python3
"""
One-shot converter: station_list_website_01012024.csv → data/stations.csv
Deduplicates by WMO ID, converts DMS coordinates to decimal degrees.
Run once from /home/pi/fldigi-venv/:  python3 build_stations_csv.py
"""

import csv
import re
import unicodedata
from pathlib import Path

SRC  = Path(__file__).parent / "data" / "station_list_website_01012024.csv"
DEST = Path(__file__).parent / "data" / "stations.csv"

# Characters to replace in station names before title-casing
_CHAR_MAP = str.maketrans({
    '\xa0': ' ',   # non-breaking space → regular space
    '´':    "'",   # acute accent used as apostrophe
    '`':    "'",   # backtick used as apostrophe
    '°':    '',    # degree sign (appears in a few names spuriously)
})


def clean_name(name: str) -> str:
    """Normalise Unicode, fix common encoding artefacts, collapse whitespace."""
    # NFC normalisation first (combines combining characters)
    name = unicodedata.normalize("NFC", name)
    # Apply character substitutions
    name = name.translate(_CHAR_MAP)
    # Collapse multiple spaces
    name = re.sub(r' {2,}', ' ', name).strip()
    return name


def dms_to_decimal(dms: str) -> float | None:
    """Convert '48 06N' / '13 40E' / '013 40W' etc. to decimal degrees."""
    m = re.match(r"(\d+)\s+(\d+)([NSEW])", dms.strip())
    if not m:
        return None
    deg, mins, direction = int(m.group(1)), int(m.group(2)), m.group(3)
    decimal = deg + mins / 60.0
    if direction in ("S", "W"):
        decimal = -decimal
    return round(decimal, 4)


def title_case(name: str) -> str:
    """Convert ALL-CAPS station names to Title Case with a few exceptions."""
    exceptions = {"AND", "OF", "THE", "DE", "DU", "LA", "LE", "LES", "D", "L"}
    words = name.replace("/", " / ").split()
    result = []
    for i, w in enumerate(words):
        upper = w.upper()
        if i == 0 or upper not in exceptions:
            result.append(w.capitalize())
        else:
            result.append(w.lower())
    return " ".join(result).replace(" / ", "/")


seen: dict[str, tuple] = {}  # wmo_id → (name, country, lat, lon)

with open(SRC, encoding="utf-8-sig") as f:
    reader = csv.reader(f, delimiter=";")
    next(reader)  # skip header
    for row in reader:
        if len(row) < 10:
            continue
        wmo_id  = row[0].strip()
        name    = row[2].strip()
        lat_raw = row[3].strip()
        lon_raw = row[4].strip()
        country = row[9].strip().upper()  # owner column

        if not wmo_id or not re.match(r"^\d{5}$", wmo_id):
            continue
        if wmo_id in seen:
            continue  # keep first occurrence only

        lat = dms_to_decimal(lat_raw)
        lon = dms_to_decimal(lon_raw)
        if lat is None or lon is None:
            continue

        name = title_case(clean_name(name))
        seen[wmo_id] = (name, country, lat, lon)

# Write compact CSV sorted by WMO ID
with open(DEST, "w", encoding="utf-8") as f:
    f.write("# WMO surface station lookup — generated from station_list_website_01012024.csv\n")
    f.write("# id,name,country,lat,lon\n")
    for wmo_id in sorted(seen):
        name, country, lat, lon = seen[wmo_id]
        f.write(f"{wmo_id},{name},{country},{lat},{lon}\n")

print(f"Written {len(seen)} stations → {DEST}")
