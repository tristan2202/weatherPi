#!/usr/bin/env python3
"""
synop_decoder.py — WMO FM-12 (AAXX), FM-13 (BBXX) and METAR/TAF decoder
=========================================================================
Produces structured dicts suitable for JSON serialisation.

Public API
----------
  decode_message(content: str) -> dict
      Top-level dispatcher.  Returns:
      {
        "type":     "AAXX" | "BBXX" | "METAR" | "TAF" | "FORECAST" |
                    "WARNING" | "UNKNOWN",
        "language": "de" | "en" | "unknown",
        "header":   { bulletin header fields },
        "stations": [ { per-station fields }, ... ],   # AAXX / BBXX
        "text":     "...",                             # METAR/TAF/plain text
        "raw":      "...",
        "errors":   [ "...", ... ]
      }

Decodable sections
------------------
FM-12 AAXX  Section 0  : iR iX h VV
            Section 1  : Nddff + 00fff, 1SnTTT, 2SnTdTd, 3PPPP, 4PPPP,
                         5appp, 6RRRt, 7wwW1W2, 8NhCLCMCH, 9GGgg
            Section 2  : Ds Vs, 0SnTw, 1PwaPwaHwaHwa, 2PwPwHwHw,
                         3dw1dw1 4dw2dw2, 5IsEsRs, 6IsEsRs
            Section 3  : 0ESnTgTg, 1SnTxTxTx, 2SnTnTnTn, 3Ejjj,
                         4Esss, 55SSS, 553SS, 554SS, 6RRRt, 8NsChshs,
                         9SPSPspsp
            Section 5  : national additional data (pass-through)
FM-13 BBXX  : ship id, position, course/speed, all Sec 1/2/3 groups
METAR/SPECI : header, wind, visibility, weather, clouds, temp, QNH,
              trends (TEMPO/BECMG/NOSIG)
TAF         : header, validity, wind, visibility, weather, clouds,
              TEMPO/BECMG/PROB/FM changes
"""

from __future__ import annotations
import csv
import re
from pathlib import Path
from typing import Any

# ══════════════════════════════════════════════════════════════════════════════
# STATION NAME LOOKUP
# ══════════════════════════════════════════════════════════════════════════════

def _load_stations() -> dict[str, str]:
    """Load data/stations.csv → {wmo_id: 'Name (CC)'}. Silent on missing file."""
    table: dict[str, str] = {}
    csv_path = Path(__file__).parent / "data" / "stations.csv"
    try:
        with open(csv_path, encoding="utf-8") as f:
            for row in csv.reader(f):
                if not row or row[0].startswith("#"):
                    continue
                if len(row) >= 3:
                    table[row[0].strip()] = f"{row[1].strip()} ({row[2].strip()})"
    except FileNotFoundError:
        pass
    return table

_STATIONS: dict[str, str] = _load_stations()

# ══════════════════════════════════════════════════════════════════════════════
# LOOKUP TABLES
# ══════════════════════════════════════════════════════════════════════════════

_WIND_DIR: dict[str, str] = {
    "00": "N",   "01": "N",   "02": "NNE", "03": "NNE", "04": "NE",
    "05": "NE",  "06": "ENE", "07": "ENE", "08": "E",   "09": "E",
    "10": "E",   "11": "ESE", "12": "ESE", "13": "SE",  "14": "SE",
    "15": "SE",  "16": "SSE", "17": "SSE", "18": "S",   "19": "S",
    "20": "S",   "21": "SSW", "22": "SSW", "23": "SW",  "24": "SW",
    "25": "SW",  "26": "WSW", "27": "WSW", "28": "W",   "29": "W",
    "30": "W",   "31": "WNW", "32": "WNW", "33": "NW",  "34": "NW",
    "35": "NW",  "36": "NNW", "99": "VRB",
}

_CLOUD_OKTAS: dict[str, str] = {
    "0": "SKC", "1": "1 okta", "2": "2 oktas", "3": "3 oktas",
    "4": "4 oktas", "5": "5 oktas", "6": "6 oktas", "7": "7 oktas",
    "8": "OVC", "9": "obscured", "/": "—",
}

_VIS_TABLE: dict[str, str] = {
    **{f"{i:02d}": f"{i*100} m" for i in range(51)},
    **{f"{i:02d}": f"{(i-50)*1000} m" if i < 56 else f"{(i-50)*1000} m"
       for i in range(51, 56)},
    "56": "6 km", "57": "7 km", "58": "8 km", "59": "9 km",
    "60": "10 km", "61": "11 km", "62": "12 km", "63": "13 km",
    "64": "14 km", "65": "15 km", "66": "16 km", "67": "17 km",
    "68": "18 km", "69": "19 km", "70": "20 km", "71": "21 km",
    "72": "22 km", "73": "23 km", "74": "24 km", "75": "25 km",
    "76": "30 km", "77": "35 km", "78": "40 km", "79": "45 km",
    "80": "50 km", "81": "55 km", "82": "60 km", "83": "65 km",
    "84": "70 km", "85": "75 km", "86": "80 km", "87": "85 km",
    "88": "90 km", "89": ">90 km", "90": "<0.1 km",
    "91": "0.1 km", "92": "0.2 km", "93": "0.5 km",
    "94": "1 km",  "95": "2 km",   "96": "4 km",
    "97": "10 km", "98": "20 km",  "99": "≥50 km",
}

_PRESENT_WX: dict[str, str] = {
    "00": "Cloud development not observed", "01": "Clouds dissolving",
    "02": "No change in cloud", "03": "Clouds developing",
    "04": "Smoke/haze visibility ≥1km", "05": "Haze",
    "06": "Widespread dust, no wind", "07": "Dust/sand raised by wind",
    "08": "Duststorm/sandstorm", "09": "Dust/sand whirls",
    "10": "Mist", "11": "Shallow fog patches",
    "12": "Continuous shallow fog", "13": "Lightning, no thunder",
    "14": "Precipitation not reaching ground", "15": "Distant precipitation",
    "16": "Precipitation near station", "17": "Thunderstorm, no precip",
    "18": "Squall", "19": "Funnel cloud",
    "20": "Drizzle (not freezing)", "21": "Rain (not freezing)",
    "22": "Snow", "23": "Rain and snow",
    "24": "Freezing drizzle", "25": "Freezing rain",
    "26": "Rain/drizzle and snow", "27": "Hail",
    "28": "Fog", "29": "Thunderstorm",
    "30": "Slight duststorm", "31": "Slight duststorm",
    "32": "Moderate duststorm", "33": "Severe duststorm",
    "34": "Severe duststorm increasing", "35": "Slight sandstorm",
    "36": "Slight sandstorm", "37": "Moderate sandstorm",
    "38": "Severe sandstorm", "39": "Severe sandstorm",
    "40": "Fog at distance", "41": "Fog in patches",
    "42": "Fog thinning, sky visible", "43": "Fog thinning, sky obscured",
    "44": "Fog, sky visible", "45": "Fog, sky obscured",
    "46": "Fog thickening, sky visible", "47": "Fog thickening, sky obscured",
    "48": "Fog with rime, sky visible", "49": "Fog with rime, sky obscured",
    "50": "Intermittent slight drizzle", "51": "Continuous slight drizzle",
    "52": "Intermittent moderate drizzle", "53": "Continuous moderate drizzle",
    "54": "Intermittent heavy drizzle", "55": "Continuous heavy drizzle",
    "56": "Slight freezing drizzle", "57": "Moderate/heavy freezing drizzle",
    "58": "Slight drizzle+rain", "59": "Moderate/heavy drizzle+rain",
    "60": "Intermittent slight rain", "61": "Continuous slight rain",
    "62": "Intermittent moderate rain", "63": "Continuous moderate rain",
    "64": "Intermittent heavy rain", "65": "Continuous heavy rain",
    "66": "Slight freezing rain", "67": "Moderate/heavy freezing rain",
    "68": "Slight rain+snow", "69": "Moderate/heavy rain+snow",
    "70": "Intermittent slight snow", "71": "Continuous slight snow",
    "72": "Intermittent moderate snow", "73": "Continuous moderate snow",
    "74": "Intermittent heavy snow", "75": "Continuous heavy snow",
    "76": "Ice needles", "77": "Snow grains",
    "78": "Isolated star-like snow", "79": "Ice pellets",
    "80": "Slight rain shower", "81": "Moderate/heavy rain shower",
    "82": "Violent rain shower", "83": "Slight rain+snow shower",
    "84": "Moderate/heavy rain+snow shower", "85": "Slight snow shower",
    "86": "Moderate/heavy snow shower", "87": "Slight hail shower",
    "88": "Moderate/heavy hail shower", "89": "Hail shower",
    "90": "Moderate/heavy hail shower", "91": "Slight rain, recent TS",
    "92": "Moderate/heavy rain, recent TS",
    "93": "Slight rain+hail, recent TS",
    "94": "Moderate/heavy rain+hail, recent TS",
    "95": "Thunderstorm, slight rain", "96": "Thunderstorm with hail",
    "97": "Heavy thunderstorm", "98": "Thunderstorm+duststorm",
    "99": "Heavy thunderstorm+hail",
}

_PAST_WX: dict[str, str] = {
    "0": "None", "1": "Cloud covering ≥½ sky",
    "2": "Cloud covering <½ sky", "3": "Sandstorm/duststorm",
    "4": "Fog", "5": "Drizzle",
    "6": "Rain", "7": "Snow",
    "8": "Shower", "9": "Thunderstorm",
}

_CL_TYPE: dict[str, str] = {
    "0": "None", "1": "Cu (small)", "2": "Cu (moderate/large)",
    "3": "Cb (no anvil)", "4": "Sc (from Cu)",
    "5": "Sc (not from Cu)", "6": "St/Fs (no precip)",
    "7": "Fs/Fc (bad weather)", "8": "Cu+Sc (diff levels)",
    "9": "Cb (anvil)", "/": "—",
}
_CM_TYPE: dict[str, str] = {
    "0": "None", "1": "As (thin)", "2": "As (dense)/Ns",
    "3": "Ac (thin, single level)", "4": "Ac patches",
    "5": "Ac (thin, multi-level)", "6": "Ac (formed from Cu)",
    "7": "Ac (duplication/Cb)", "8": "Ac+As/Ns",
    "9": "Ac (chaotic sky)", "/": "—",
}
_CH_TYPE: dict[str, str] = {
    "0": "None", "1": "Ci filiformis/Ci uncinus",
    "2": "Ci spissatus (near Cb)", "3": "Ci spissatus/Cs (not covering sky)",
    "4": "Ci uncinus/Ci fibratus (invading)", "5": "Cs (covering <45° alt)",
    "6": "Cs (covering >45° alt)", "7": "Cs covering whole sky",
    "8": "Cs not covering sky", "9": "Cc", "/": "—",
}

_PRES_TEND: dict[str, str] = {
    "0": "Rising then falling", "1": "Rising then steady",
    "2": "Rising steadily", "3": "Rising unsteadily",
    "4": "Steady", "5": "Falling then rising",
    "6": "Falling then steady", "7": "Falling steadily",
    "8": "Falling unsteadily",
}

_PRECIP_TIME: dict[str, str] = {
    "1": "6h", "2": "12h", "3": "18h", "4": "24h",
    "5": "1h", "6": "2h", "7": "3h", "8": "9h", "9": "15h", "0": "missing",
}

_GROUND_STATE: dict[str, str] = {
    "0": "Dry", "1": "Moist", "2": "Wet", "3": "Flooded",
    "4": "Frozen", "5": "Glaze", "6": "Loose dry dust/sand",
    "7": "Thin loose dry dust/sand", "8": "Loose wet dust/sand",
    "9": "Extremely dry/cracked",
}

_SEA_STATE: dict[str, str] = {
    "0": "Glassy (calm)", "1": "Rippled (<0.1m)", "2": "Wavelets (0.1–0.5m)",
    "3": "Slight (0.5–1.25m)", "4": "Moderate (1.25–2.5m)",
    "5": "Rough (2.5–4m)", "6": "Very rough (4–6m)",
    "7": "High (6–9m)", "8": "Very high (9–14m)", "9": "Phenomenal (>14m)",
}

_CLOUD_HEIGHT: dict[str, str] = {
    "0": "<50 m", "1": "50–100 m", "2": "100–200 m", "3": "200–300 m",
    "4": "300–600 m", "5": "600–1000 m", "6": "1000–1500 m",
    "7": "1500–2000 m", "8": "2000–2500 m", "9": ">2500 m or none",
}

# METAR weather codes → human readable
_METAR_WX: dict[str, str] = {
    "DZ": "drizzle", "RA": "rain", "SN": "snow", "SG": "snow grains",
    "IC": "ice crystals", "PL": "ice pellets", "GR": "hail",
    "GS": "small hail", "UP": "unknown precipitation",
    "FG": "fog", "BR": "mist", "HZ": "haze", "DU": "dust",
    "SA": "sand", "VA": "volcanic ash", "SQ": "squall",
    "PO": "dust whirls", "DS": "duststorm", "SS": "sandstorm",
    "FC": "funnel cloud", "TS": "thunderstorm", "SH": "showers",
    "FZ": "freezing", "MI": "shallow", "BC": "patches",
    "PR": "partial", "DR": "drifting", "BL": "blowing",
    "+": "heavy ", "-": "light ", "VC": "in vicinity",
}

_METAR_CLOUD: dict[str, str] = {
    "FEW": "few", "SCT": "scattered", "BKN": "broken",
    "OVC": "overcast", "SKC": "sky clear", "CLR": "clear",
    "CAVOK": "CAVOK", "NSC": "no significant cloud",
    "VV": "vertical visibility",
}


# ══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def _sign(s: str) -> int:
    """SYNOP sign digit: '0'=positive, '1'=negative."""
    return 1 if s == "0" else -1


def _temp(s: str, d: str) -> float | None:
    """Decode SnTTT where s=sign digit, d=3-digit value → °C."""
    try:
        return _sign(s) * int(d) / 10
    except (ValueError, TypeError):
        return None


def _ws(ff: str, unit: str) -> str:
    """Format wind speed with unit."""
    try:
        v = int(ff)
        return f"{v} {'kt' if unit == 'kt' else 'm/s'}"
    except ValueError:
        return "—"


def _dir(dd: str) -> str:
    return _WIND_DIR.get(dd.zfill(2), f"{int(dd) * 10}°") if dd.isdigit() else dd


# ══════════════════════════════════════════════════════════════════════════════
# LANGUAGE DETECTION
# ══════════════════════════════════════════════════════════════════════════════

_DE_KEYWORDS = re.compile(
    r'\b(SEEWETTER|VORHERSAGE|KÜSTE|OSTSEE|NORDSEE|WARNUNG|STURM|'
    r'SEEGEBIET|WINDSTÄRKE|BÖEN|WELLENHOEHE|NIEDERSCHLAG|SICHT|'
    r'TEMPERATUR|BEDECKT|HEITER|WOLKEN|SCHNEE|REGEN|NEBEL)\b', re.I)
_EN_KEYWORDS = re.compile(
    r'\b(FORECAST|WARNING|GALE|STORM|VISIBILITY|TEMPERATURE|'
    r'PRECIPITATION|WIND|CLOUD|RAIN|SNOW|FOG|PRESSURE|OUTLOOK)\b', re.I)


def _detect_language(text: str) -> str:
    de = len(_DE_KEYWORDS.findall(text))
    en = len(_EN_KEYWORDS.findall(text))
    if de == 0 and en == 0:
        return "unknown"
    return "de" if de >= en else "en"


# ══════════════════════════════════════════════════════════════════════════════
# BULLETIN HEADER PARSER  (WMO abbreviated heading TTAAii CCCC YYGGgg)
# ══════════════════════════════════════════════════════════════════════════════

_HDR_RE = re.compile(
    r'([A-Z]{4}\d{2})\s+([A-Z]{4})\s+(\d{6})'
)

def _parse_bulletin_header(text: str) -> dict:
    m = _HDR_RE.search(text[:120])
    if not m:
        return {}
    tt, aa, ii = m.group(1)[:2], m.group(1)[2:4], m.group(1)[4:6]
    cccc = m.group(2)
    day, hh, mm = m.group(3)[:2], m.group(3)[2:4], m.group(3)[4:6]
    return {
        "wmo_id":     m.group(1),
        "originator": cccc,
        "day":        int(day),
        "time_utc":   f"{hh}:{mm}",
        "tt":         tt,
        "aa":         aa,
        "seq":        ii,
    }


# ══════════════════════════════════════════════════════════════════════════════
# SYNOP SECTION PARSERS
# ══════════════════════════════════════════════════════════════════════════════

def _parse_section1(tokens: list[str], wind_unit: str) -> dict:
    """Parse FM-12/13 Section 1 groups."""
    r: dict[str, Any] = {}
    i = 0
    while i < len(tokens):
        g = tokens[i]
        if not re.match(r'^[\d/]{5}$', g):
            i += 1
            continue

        # Nddff — cloud cover, wind direction, wind speed
        if re.match(r'^[0-9/][0-9/][0-9/][0-9/][0-9/]$', g) and "wind_dir" not in r:
            N, dd, ff = g[0], g[1:3], g[3:5]
            if dd != "//" and ff != "//":
                r["cloud_cover_oktas"] = _CLOUD_OKTAS.get(N, N)
                r["wind_dir"]          = _dir(dd) if dd != "99" else "VRB"
                r["wind_speed"]        = _ws(ff, wind_unit)
                if ff == "99" and i + 1 < len(tokens):
                    nxt = tokens[i + 1]
                    if re.match(r'^00\d{3}$', nxt):
                        r["wind_speed"] = _ws(nxt[2:], wind_unit)
                        i += 1

        # 1SnTTT — air temperature
        elif g[0] == "1" and re.match(r'^1[01]\d{3}$', g):
            v = _temp(g[1], g[2:])
            if v is not None:
                r["temp_c"] = v

        # 2SnTdTdTd — dewpoint
        elif g[0] == "2" and re.match(r'^2[01]\d{3}$', g):
            v = _temp(g[1], g[2:])
            if v is not None:
                r["dewpoint_c"] = v
                r["rh_pct"] = _rh(r.get("temp_c"), v)

        # 3PPPP — station pressure
        elif g[0] == "3" and re.match(r'^3\d{4}$', g):
            v = int(g[1:]) / 10
            # Values < 200.0 are stored as P-1000 (i.e. 500→1050.0, 001→1000.1)
            if v < 200.0:
                v += 1000.0
            r["pressure_station_hpa"] = v

        # 4PPPP — sea level pressure
        elif g[0] == "4" and re.match(r'^4\d{4}$', g):
            v = int(g[1:]) / 10
            if v < 200.0:
                v += 1000.0
            r["pressure_msl_hpa"] = v

        # 5appp — pressure tendency
        elif g[0] == "5" and re.match(r'^5\d{4}$', g):
            r["pressure_tendency"] = _PRES_TEND.get(g[1], g[1])
            r["pressure_change_hpa"] = int(g[2:]) / 10

        # 6RRRt — precipitation
        elif g[0] == "6" and re.match(r'^6\d{4}$', g):
            rrr, t = g[1:4], g[4]
            if rrr != "///":
                rrr_v = int(rrr)
                if rrr_v == 990:
                    r["precip_mm"] = 0.1
                elif rrr_v <= 988:
                    r["precip_mm"] = float(rrr_v)
                else:
                    r["precip_mm"] = "trace"
                r["precip_period"] = _PRECIP_TIME.get(t, t)

        # 7wwW1W2 — present and past weather
        elif g[0] == "7" and re.match(r'^7\d{4}$', g):
            ww, w1, w2 = g[1:3], g[3], g[4]
            r["present_weather"] = _PRESENT_WX.get(ww, f"code {ww}")
            r["past_weather_1"]  = _PAST_WX.get(w1, w1)
            r["past_weather_2"]  = _PAST_WX.get(w2, w2)

        # 8NhCLCMCH — cloud layers
        elif g[0] == "8" and re.match(r'^8[0-9/][0-9/][0-9/][0-9/]$', g):
            r["cloud_low_base_h"]  = _CLOUD_HEIGHT.get(g[1], g[1])
            r["cloud_CL"]          = _CL_TYPE.get(g[2], g[2])
            r["cloud_CM"]          = _CM_TYPE.get(g[3], g[3])
            r["cloud_CH"]          = _CH_TYPE.get(g[4], g[4])

        # 9GGgg — observation time
        elif g[0] == "9" and re.match(r'^9\d{4}$', g):
            r["obs_time_utc"] = f"{g[1:3]}:{g[3:5]}"

        i += 1
    return r


def _parse_section2(tokens: list[str]) -> dict:
    """Section 2 — sea surface / swell data."""
    r: dict[str, Any] = {}
    for g in tokens:
        if not re.match(r'^[\d/]{5}$', g):
            continue
        # 0SnTw — sea surface temperature
        if re.match(r'^0[01]\d{3}$', g):
            v = _temp(g[1], g[2:])
            if v is not None:
                r["sea_surface_temp_c"] = v
        # 1PwaPwaHwaHwa — wind wave period & height
        elif re.match(r'^1\d{4}$', g):
            r["wind_wave_period_s"] = int(g[1:3])
            r["wind_wave_height_m"] = int(g[3:]) / 2
        # 2PwPwHwHw — swell period & height
        elif re.match(r'^2\d{4}$', g):
            r["swell_period_s"] = int(g[1:3])
            r["swell_height_m"] = int(g[3:]) / 2
        # 6IsEsRs — ice accretion
        elif re.match(r'^6\d{4}$', g):
            r["ice_accretion"] = g[1:]
    return r


def _parse_section3(tokens: list[str]) -> dict:
    """Section 3 — additional daily data."""
    r: dict[str, Any] = {}
    for g in tokens:
        if not re.match(r'^[\d/]{5}$', g):
            continue
        # 0ESnTgTg — ground state and temperature
        if re.match(r'^0[0-9][01]\d{3}$', g):
            r["ground_state"]   = _GROUND_STATE.get(g[1], g[1])
            v = _temp(g[2], g[3:])
            if v is not None:
                r["ground_temp_c"] = v
        # 1SnTxTxTx — max temperature
        elif re.match(r'^1[01]\d{3}$', g):
            v = _temp(g[1], g[2:])
            if v is not None:
                r["temp_max_c"] = v
        # 2SnTnTnTn — min temperature
        elif re.match(r'^2[01]\d{3}$', g):
            v = _temp(g[1], g[2:])
            if v is not None:
                r["temp_min_c"] = v
        # 3Ejjj — evaporation
        elif re.match(r'^3[0-9]\d{3}$', g) and g[1] != '/':
            r["evaporation_mm"] = int(g[2:]) / 10
        # 4Esss — snow depth
        elif re.match(r'^4[0-9]\d{3}$', g):
            r["ground_state_snow"] = _GROUND_STATE.get(g[1], g[1])
            sss = int(g[2:])
            r["snow_depth_cm"] = "traces" if sss == 997 else ("999+" if sss == 999 else sss)
        # 55SSS — sunshine duration
        elif re.match(r'^55\d{3}$', g):
            r["sunshine_hours"] = int(g[2:]) / 10
        # 553SS / 554SS — sunshine sub-periods (ignore, already have 55SSS)
        elif re.match(r'^55[34]\d{2}$', g):
            pass
        # 6RRRt — 24h precipitation (section 3 version)
        elif re.match(r'^6\d{4}$', g):
            rrr, t = g[1:4], g[4]
            if rrr != "///":
                rrr_v = int(rrr)
                if rrr_v == 990:
                    r["precip_24h_mm"] = 0.1
                elif rrr_v <= 988:
                    r["precip_24h_mm"] = float(rrr_v)
                else:
                    r["precip_24h_mm"] = "trace"
                r["precip_24h_period"] = _PRECIP_TIME.get(t, t)
        # 8NsChshs — additional cloud layer (section 3 cloud group)
        elif re.match(r'^8[0-9/][0-9/]\d{2}$', g):
            r["cloud_layer_ns"]  = _CLOUD_OKTAS.get(g[1], g[1])
            r["cloud_layer_C"]   = g[2]
            r["cloud_layer_h"]   = int(g[3:]) * 30  # in metres
        # 9SpSpspsp — special phenomena (pass-through, no decode needed)
    return r


def _rh(t: float | None, td: float | None) -> int | None:
    """Approximate relative humidity from temp and dewpoint."""
    if t is None or td is None:
        return None
    try:
        return round(100 * (112 - 0.1 * t + td) ** 8 / (112 + 0.9 * t) ** 8)
    except Exception:
        return None


def _split_sections(tokens: list[str]) -> dict[str, list[str]]:
    """Split token list into sections 0–5 by marker tokens (111, 222, 333, 444, 555)."""
    sections: dict[str, list[str]] = {"0": [], "1": [], "2": [], "3": [], "4": [], "5": []}
    current = "1"
    markers = {"111": "1", "222": "2", "333": "3", "444": "4", "555": "5"}
    for tok in tokens:
        if tok in markers:
            current = markers[tok]
        else:
            sections[current].append(tok)
    return sections


# ══════════════════════════════════════════════════════════════════════════════
# FM-12 AAXX DECODER
# ══════════════════════════════════════════════════════════════════════════════

def _decode_aaxx(content: str) -> dict:
    errors: list[str] = []
    header = _parse_bulletin_header(content)

    # Locate AAXX block
    m = re.search(r'AAXX\s+(\d{5})', content)
    if not m:
        return {"type": "AAXX", "header": header, "stations": [],
                "errors": ["AAXX section not found"], "raw": content}

    day_hhmm = m.group(1)
    day   = int(day_hhmm[:2])
    hour  = int(day_hhmm[2:4])
    iw    = day_hhmm[4]
    wind_unit = "kt" if iw in ("3", "4") else "m/s"

    # Everything after AAXX YYGGi is station data
    body = content[m.end():].strip()

    # Split bulletin into individual station reports (delimited by = or ;)
    raw_reports = re.split(r'[=;]', body)
    stations: list[dict] = []

    for raw in raw_reports:
        raw = raw.strip()
        if not raw:
            continue
        tokens = raw.split()
        if not tokens:
            continue

        # First token should be station number (IIiii — 5 digits)
        stn_id = tokens[0] if re.match(r'^\d{5}$', tokens[0]) else None
        if not stn_id:
            continue

        # Second token: iR iX h VV (optional)
        sec0: dict[str, Any] = {"station_id": stn_id}
        if stn_id in _STATIONS:
            sec0["station_name"] = _STATIONS[stn_id]
        start = 1
        if len(tokens) > 1 and re.match(r'^\d{5}$', tokens[1]):
            g = tokens[1]
            sec0["precip_indicator"] = g[0]
            sec0["station_type"]     = g[1]
            sec0["cloud_base_h"]     = _CLOUD_HEIGHT.get(g[2], g[2])
            vis_code = g[3:5]
            sec0["visibility"]       = _VIS_TABLE.get(vis_code, f"code {vis_code}")
            start = 2

        secs = _split_sections(tokens[start:])
        s1   = _parse_section1(secs["1"], wind_unit)
        s2   = _parse_section2(secs["2"])
        s3   = _parse_section3(secs["3"])

        station: dict[str, Any] = {
            **sec0,
            "obs_day": day, "obs_hour_utc": hour,
            **s1, **s2, **s3,
        }
        stations.append(station)

    return {
        "type": "AAXX",
        "header": header,
        "wind_unit": wind_unit,
        "stations": stations,
        "errors": errors,
        "raw": content,
    }


# ══════════════════════════════════════════════════════════════════════════════
# FM-13 BBXX DECODER  (replaces old parse_bbxx)
# ══════════════════════════════════════════════════════════════════════════════

def _decode_bbxx(content: str) -> dict:
    errors: list[str] = []
    header = _parse_bulletin_header(content)

    m = re.search(r'BBXX', content)
    if not m:
        return {"type": "BBXX", "header": header, "stations": [],
                "errors": ["BBXX marker not found"], "raw": content}

    body   = content[m.end():].strip()
    # Ship reports also delimited by = or ;
    raw_reports = re.split(r'[=;]', body)
    stations: list[dict] = []

    for raw in raw_reports:
        raw = raw.strip()
        if not raw:
            continue
        tokens = raw.split()
        if len(tokens) < 3:
            continue

        ship_id = tokens[0]
        stn: dict[str, Any] = {"ship_id": ship_id}

        # YYGGiw
        if re.match(r'^\d{5}$', tokens[1]):
            g = tokens[1]
            stn["obs_day"]    = int(g[:2])
            stn["obs_hour_utc"] = int(g[2:4])
            wind_unit = "kt" if g[4] in ("3", "4") else "m/s"
            stn["wind_unit"]  = wind_unit
        else:
            wind_unit = "m/s"

        rest = tokens[2:]

        # Position: 99LaLaLa QcLoLoLoLo
        pos_m = None
        for j, t in enumerate(rest):
            if re.match(r'^99\d{3}$', t) and j + 1 < len(rest):
                lo = rest[j + 1]
                if re.match(r'^\d{5}$', lo):
                    lat = int(t[2:]) / 10
                    q   = int(lo[0])
                    lon = int(lo[1:]) / 10
                    if q in (3, 5): lat = -lat
                    if q in (5, 7): lon = -lon
                    stn["lat"] = round(lat, 1)
                    stn["lon"] = round(lon, 1)
                    pos_m = j + 2
                    break

        body_tokens = rest[pos_m:] if pos_m else rest

        # Marsden square / ship course / speed (optional 222 section)
        secs = _split_sections(body_tokens)
        s1   = _parse_section1(secs["1"], wind_unit)
        s2   = _parse_section2(secs["2"])
        s3   = _parse_section3(secs["3"])

        stn.update({**s1, **s2, **s3})
        stations.append(stn)

    return {
        "type": "BBXX",
        "header": header,
        "stations": stations,
        "errors": errors,
        "raw": content,
    }


# ══════════════════════════════════════════════════════════════════════════════
# METAR / SPECI DECODER
# ══════════════════════════════════════════════════════════════════════════════

def _decode_metar(content: str) -> dict:
    """Decode a single METAR or SPECI report."""
    errors: list[str] = []
    result: dict[str, Any] = {}
    header = _parse_bulletin_header(content)

    # Find the METAR/SPECI line
    m = re.search(r'(METAR|SPECI)\s+(?:COR\s+)?([A-Z]{4})\s+(\d{6})Z', content)
    if not m:
        return {"type": "METAR", "header": header, "reports": [],
                "errors": ["No METAR line found"], "raw": content}

    result["report_type"] = m.group(1)
    result["icao"]        = m.group(2)
    dt = m.group(3)
    result["day"]         = int(dt[:2])
    result["time_utc"]    = f"{dt[2:4]}:{dt[4:6]}"

    line = content[m.end():].strip().split('\n')[0]
    tokens = line.split()
    i = 0

    # AUTO / NIL
    if tokens and tokens[0] in ("AUTO", "NIL", "COR"):
        result["modifier"] = tokens[0]
        i += 1

    # Wind: dddffKT or dddffMPS, gusts dddff Gff
    if i < len(tokens) and re.match(r'^\d{5}(KT|MPS|KMH)$|^VRB\d{2}(KT|MPS)$', tokens[i]):
        wt = tokens[i]
        unit = "kt" if "KT" in wt else ("m/s" if "MPS" in wt else "km/h")
        dd = wt[:3]
        ff = wt[3:5]
        result["wind_dir"]   = "VRB" if dd == "VRB" else _dir(dd)
        result["wind_speed"] = f"{int(ff)} {unit}"
        if i + 1 < len(tokens) and tokens[i + 1].startswith("G"):
            result["wind_gust"] = f"{int(tokens[i+1][1:3])} {unit}"
            i += 1
        i += 1

    # Visibility
    if i < len(tokens) and re.match(r'^\d{4}$', tokens[i]):
        v = int(tokens[i])
        result["visibility"] = "CAVOK" if v == 9999 else (f"{v} m" if v < 5000 else f"{v/1000:.0f} km")
        i += 1
    elif i < len(tokens) and tokens[i] == "CAVOK":
        result["visibility"] = "CAVOK"
        i += 1

    # Weather phenomena
    wx_list = []
    while i < len(tokens) and re.match(r'^[\+\-]?(VC)?(MI|BC|PR|DR|BL|SH|TS|FZ)?(DZ|RA|SN|SG|IC|PL|GR|GS|UP|FG|BR|HZ|DU|SA|VA|SQ|PO|DS|SS|FC)+$', tokens[i]):
        code = tokens[i]
        desc_parts = []
        for k, v in _METAR_WX.items():
            if k in code:
                desc_parts.append(v.strip())
        wx_list.append(" ".join(dict.fromkeys(desc_parts)) or code)
        i += 1
    if wx_list:
        result["weather"] = wx_list

    # Clouds
    cloud_list = []
    while i < len(tokens) and re.match(r'^(FEW|SCT|BKN|OVC|VV)\d{3}(CB|TCU)?$|^(SKC|CLR|NSC|NCD|CAVOK)$', tokens[i]):
        ct = tokens[i]
        if ct in ("SKC", "CLR", "NSC", "NCD", "CAVOK"):
            cloud_list.append(ct)
        else:
            amt = ct[:3] if not ct.startswith("VV") else "VV"
            ht  = int(ct[3:6]) * 100 if re.match(r'\d{3}', ct[3:6]) else None
            cb  = ct[6:] if len(ct) > 6 else ""
            layer = f"{_METAR_CLOUD.get(amt, amt)}"
            if ht is not None:
                layer += f" {ht} ft"
            if cb:
                layer += f" ({cb})"
            cloud_list.append(layer)
        i += 1
    if cloud_list:
        result["clouds"] = cloud_list

    # Temperature / dewpoint
    if i < len(tokens) and re.match(r'^M?\d{2}/M?\d{2}$', tokens[i]):
        parts = tokens[i].split("/")
        result["temp_c"]     = -int(parts[0][1:]) if parts[0].startswith("M") else int(parts[0])
        result["dewpoint_c"] = -int(parts[1][1:]) if parts[1].startswith("M") else int(parts[1])
        result["rh_pct"]     = _rh(result["temp_c"], result["dewpoint_c"])
        i += 1

    # QNH
    if i < len(tokens) and re.match(r'^[QA]\d{4}$', tokens[i]):
        qnh = tokens[i]
        result["qnh"] = f"{qnh[1:]} hPa" if qnh[0] == "Q" else f"{qnh[1:]} inHg"
        i += 1

    # Trends
    trend_tokens = tokens[i:]
    for kw in ("NOSIG", "TEMPO", "BECMG"):
        if kw in trend_tokens:
            result["trend"] = kw
            break

    return {
        "type":    result.get("report_type", "METAR"),
        "header":  header,
        "reports": [result],
        "errors":  errors,
        "raw":     content,
    }


# ══════════════════════════════════════════════════════════════════════════════
# TAF DECODER
# ══════════════════════════════════════════════════════════════════════════════

def _decode_taf(content: str) -> dict:
    """Lightweight TAF decoder — extracts header, validity, base conditions,
    and change groups (TEMPO/BECMG/PROB/FM)."""
    header = _parse_bulletin_header(content)
    errors: list[str] = []

    m = re.search(r'TAF\s+(?:AMD\s+|COR\s+)?([A-Z]{4})\s+(\d{6})Z\s+(\d{4}/\d{4})', content)
    if not m:
        return {"type": "TAF", "header": header, "reports": [],
                "errors": ["No TAF line found"], "raw": content}

    icao     = m.group(1)
    issue_dt = m.group(2)
    valid    = m.group(3)
    issue_h  = f"{issue_dt[2:4]}:{issue_dt[4:6]}"

    # Split into base + change groups
    body  = content[m.end():].strip()
    parts = re.split(r'(?=\b(?:TEMPO|BECMG|PROB\d{2}|FM\d{6})\b)', body)

    def _parse_taf_group(text: str) -> dict:
        g: dict[str, Any] = {}
        # Wind
        wm = re.search(r'(\d{3}|VRB)(\d{2,3})(G\d{2,3})?(KT|MPS|KMH)', text)
        if wm:
            g["wind_dir"]   = "VRB" if wm.group(1) == "VRB" else _dir(wm.group(1))
            unit = "kt" if wm.group(4) == "KT" else "m/s"
            g["wind_speed"] = f"{int(wm.group(2))} {unit}"
            if wm.group(3):
                g["wind_gust"] = f"{int(wm.group(3)[1:])} {unit}"
        # Visibility
        vm = re.search(r'\b(\d{4})\b', text)
        if vm:
            v = int(vm.group(1))
            g["visibility"] = "≥10 km" if v == 9999 else (f"{v} m" if v < 5000 else f"{v/1000:.0f} km")
        if "CAVOK" in text:
            g["visibility"] = "CAVOK"
        # Clouds
        clouds = re.findall(r'(FEW|SCT|BKN|OVC|VV)(\d{3})(CB|TCU)?', text)
        if clouds:
            g["clouds"] = [f"{_METAR_CLOUD.get(amt, amt)} {int(ht)*100} ft{'('+cb+')' if cb else ''}"
                           for amt, ht, cb in clouds]
        # Weather
        wx = re.findall(r'[\+\-]?(VC|MI|BC|PR|DR|BL|SH|TS|FZ)?(?:DZ|RA|SN|SG|IC|PL|GR|GS|FG|BR|HZ|DU|SA|TS)+', text)
        if wx:
            g["weather"] = wx
        return g

    base_group = _parse_taf_group(parts[0])
    changes = []
    for part in parts[1:]:
        ctype = re.match(r'^(TEMPO|BECMG|PROB\d{2}|FM\d{6})', part)
        if ctype:
            cg = {"change_type": ctype.group(1)}
            vm = re.search(r'(\d{4}/\d{4})', part)
            if vm:
                cg["validity"] = vm.group(1)
            cg.update(_parse_taf_group(part))
            changes.append(cg)

    report = {
        "icao":      icao,
        "issued":    issue_h,
        "valid":     valid,
        **base_group,
        "changes":   changes,
    }
    return {
        "type":    "TAF",
        "header":  header,
        "reports": [report],
        "errors":  errors,
        "raw":     content,
    }


# ══════════════════════════════════════════════════════════════════════════════
# PLAIN TEXT (FORECAST / WARNING)
# ══════════════════════════════════════════════════════════════════════════════

def _decode_text(content: str, msg_type: str) -> dict:
    header = _parse_bulletin_header(content)
    return {
        "type":     msg_type,
        "language": _detect_language(content),
        "header":   header,
        "text":     content.strip(),
        "errors":   [],
        "raw":      content,
    }


# ══════════════════════════════════════════════════════════════════════════════
# TOP-LEVEL DISPATCHER
# ══════════════════════════════════════════════════════════════════════════════

def decode_message(content: str) -> dict:
    """Decode a received RTTY/NAVTEX message.

    Returns a dict with at minimum:
      type, language, header, errors, raw
    Plus type-specific keys: stations (AAXX/BBXX) or reports (METAR/TAF)
    or text (FORECAST/WARNING).
    """
    c = content.upper()
    result: dict

    if "AAXX" in c:
        result = _decode_aaxx(content)
    elif "BBXX" in c:
        result = _decode_bbxx(content)
    elif re.search(r'\b(METAR|SPECI)\b', c):
        result = _decode_metar(content)
    elif re.search(r'\bTAF\b', c):
        result = _decode_taf(content)
    elif any(x in c for x in ("SEEWETTERBERICHT", "SEA WEATHER", "COASTAL FORECAST",
                               "VORHERSAGE", "FORECAST")):
        result = _decode_text(content, "FORECAST")
    elif any(x in c for x in ("WARNING", "WARNUNG", "GALE", "STURM")):
        result = _decode_text(content, "WARNING")
    else:
        result = _decode_text(content, "RTTY")

    # Attach language if not already set
    if "language" not in result:
        result["language"] = _detect_language(content)

    return result


# ══════════════════════════════════════════════════════════════════════════════
# CLI self-test
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import json, sys
    text = sys.stdin.read() if not sys.stdin.isatty() else """
ZCZC 592
SMEU47 EDZW 131800
AAXX 13181
12120 12982 31806 10109 20014 30054 40058 53001 60002 80002
333 10156 20048 91117 91213 93000=
12330 12982 21602 10131 20045 39971 40077 56014 60002 80002
333 10168 20043 91207 93000=
NNNN
"""
    result = decode_message(text)
    print(json.dumps(result, indent=2, ensure_ascii=False))