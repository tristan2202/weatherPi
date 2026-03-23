#!/usr/bin/env python3
"""
WeatherPi — FLdigi NAVTEX/RTTY Logger  v7
==========================================
Main daemon.  Imports autocorrect logic from wordlist.py.
HTML template loaded from templates/index.html by Flask.

Changes v7:
  - Quality indicator: 'good' / 'truncated' / 'fragment' stored per message
  - Debug logging: --debug / -d flag writes timestamped processing log
  - DB schema: quality column added (ALTER TABLE migration for existing DBs)

Run:  python3 weatherpi.py
      python3 weatherpi.py --debug      # enable processing log
"""

import argparse
import logging
import logging.handlers
import os
import sys
import xmlrpc.client
import socket
import time
import sqlite3
import subprocess
import json
import re
import csv
import queue
import threading
import collections
from datetime import datetime, timezone, timedelta
from pathlib import Path

_BASE_DIR  = Path(__file__).resolve().parent
_DATA_HOME = Path("/home/pi")
_DATA_HOME.mkdir(parents=True, exist_ok=True)

from flask import Flask, jsonify, render_template, request, Response, stream_with_context

# ── CLI args ──────────────────────────────────────────────────────────────────
_parser = argparse.ArgumentParser(description="WeatherPi maritime radio logger")
_parser.add_argument("--debug", "-d", action="store_true",
                     help="Enable processing debug log (weatherpi_debug.log)")
_args = _parser.parse_args()

DEBUG_LOG = _args.debug

# ── Logging setup ─────────────────────────────────────────────────────────────
_log = logging.getLogger("weatherpi")
_log.setLevel(logging.DEBUG)
# Console handler always active
_ch = logging.StreamHandler()
_ch.setLevel(logging.INFO)
_ch.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
_log.addHandler(_ch)

# File handler always active — rotates at 5 MB, keeps 3 archives
_fh = logging.handlers.RotatingFileHandler(
    _DATA_HOME / "weatherpi.log",
    maxBytes=5 * 1024 * 1024,
    backupCount=3,
    encoding="utf-8",
)
_fh.setLevel(logging.DEBUG if DEBUG_LOG else logging.INFO)
_fh.setFormatter(logging.Formatter(
    "%(asctime)s  %(levelname)-7s  %(message)s", "%Y-%m-%d %H:%M:%S"
))
_log.addHandler(_fh)
if DEBUG_LOG:
    _log.info("Debug logging active — level DEBUG")


def dlog(msg: str) -> None:
    """Write a debug-level entry — only appears when --debug is active."""
    _log.debug(msg)

from wordlist import (
    autocorrect_message,
    enrich_lexicon_from_db,
    _corpus_words,
    _runtime_lexicon,
    _MARITIME_BASE,
)

try:
    from synop_decoder import decode_message as _decode_msg
except ImportError:
    _decode_msg = None
    _log.warning("[synop_decoder] Module not found — decoded_json will be null")

# ══════════════════════════════════════════════════════════════════════════════
# CONFIG
# ══════════════════════════════════════════════════════════════════════════════

RPC_URL       = "http://127.0.0.1:7362"
DB_FILE       = _DATA_HOME / "navtex_messages.db"
DATA_DIR      = _BASE_DIR / "data"
POLL_INTERVAL = 10
WEB_PORT      = 8080
RPC_TIMEOUT   = 8

MSG_MAX_CHARS            = 8000
MSG_MIN_CHARS            = 20
PREAMBLE_NOISE_THRESHOLD = 0.60
PREAMBLE_INSPECT_LEN     = 80

# ══════════════════════════════════════════════════════════════════════════════
# PROFILES
# ══════════════════════════════════════════════════════════════════════════════

PROFILES: dict[str, dict] = {
    "rtty450": {
        "label":      "RTTY 450 Hz",
        "desc":       "SW · 50 baud",
        "service":    "fldigi-rtty450.service",

        "modem":      "RTTY",
        "carrier":    995,
    },
    "rtty85": {
        "label":      "RTTY 85 Hz",
        "desc":       "LW · 50 baud",
        "service":    "fldigi-rtty85.service",

        "modem":      "RTTY",
        "carrier":    995,
    },
    "navtex": {
        "label":      "NAVTEX",
        "desc":       "518 kHz · SitorB · 100 baud",
        "service":    "fldigi-navtex.service",

        "modem":      "NAVTEX",
        "carrier":    1000,
    },
}


active_profile: dict[str, str] = {"name": "rtty450"}

# Active frequency tag — set by /api/set_frequency/<tag>
active_frequency: dict[str, str] = {"tag": "navtex_518"}

FREQUENCY_LABELS: dict[str, dict] = {
    "navtex_518": {"label": "518 kHz",     "instruction": "Tune your receiver to 518 kHz USB\nNAVTEX International — SITOR-B 100 baud"},
    "navtex_490": {"label": "490 kHz",     "instruction": "Tune your receiver to 490 kHz USB\nNAVTEX Local — SITOR-B 100 baud"},
    "rtty_prog1": {"label": "RTTY Prog 1", "instruction": "Tune your receiver to the DWD Programme 1 frequency\nRTTY 50 baud — check schedule for active frequency"},
    "rtty_prog2": {"label": "RTTY Prog 2", "instruction": "Tune your receiver to the DWD Programme 2 frequency\nRTTY 50 baud — check schedule for active frequency"},
    "rtty_lw":    {"label": "147.3 kHz",   "instruction": "Tune your receiver to 147.3 kHz USB\nDDH47 — DWD RTTY LW 50 baud"},
}

# ══════════════════════════════════════════════════════════════════════════════
# DWD SCHEDULE — CSV LOADER
# ══════════════════════════════════════════════════════════════════════════════
# Expected CSV columns:
#   col 0 : Start time as "HH:MM", or special string like "as available"
#   col 1 : Content description
#   col 2 : WMO heading / identifier
#
# Duration is derived from the gap to the next entry.
# Returns list of (start_hhmm_int, duration_min, description, wmo) tuples.

def _parse_time(t: str) -> int | None:
    """'HH:MM' → integer HHMM.  Returns None for unparseable values."""
    m = re.match(r'^(\d{1,2}):(\d{2})$', t.strip())
    return int(m.group(1)) * 100 + int(m.group(2)) if m else None


def _load_schedule_csv(path: Path) -> list[tuple]:
    """
    Load one DWD schedule CSV and return sorted
    (start_hhmm, duration_min, description, wmo) tuples.
    Duration = gap to next entry (minimum 1 min); last entry defaults to 30 min.
    """
    rows = []
    try:
        with open(path, newline='', encoding='utf-8-sig') as f:
            reader = csv.reader(f)
            next(reader, None)      # skip header row
            for line in reader:
                if len(line) < 3:
                    continue
                t    = _parse_time(line[0])
                desc = line[1].strip()
                wmo  = re.sub(r'\s+', ' ', line[2].strip()).split()[0] if line[2].strip() else '—'
                if t is None or not desc:
                    continue
                rows.append((t, desc, wmo))
    except FileNotFoundError:
        _log.warning(f"[schedule] CSV not found: {path} — using fallback")
        return []
    except Exception as exc:
        _log.warning(f"[schedule] Error reading {path}: {exc}")
        return []

    rows.sort(key=lambda x: x[0])

    result = []
    for i, (t, desc, wmo) in enumerate(rows):
        if i + 1 < len(rows):
            nt       = rows[i + 1][0]
            nt_norm  = nt if nt >= t else nt + 2400
            t_min    = (t // 100) * 60 + (t % 100)
            n_min    = (nt_norm // 100) * 60 + (nt_norm % 100)
            duration = max(1, n_min - t_min)
        else:
            duration = 30
        result.append((t, duration, desc, wmo))

    return result


def _load_all_schedules() -> dict:
    """Load both programme CSVs; fall back to minimal hardcoded stubs if missing."""
    p1 = _load_schedule_csv(DATA_DIR / "schedule_prog1.csv") or _P1_FALLBACK
    p2 = _load_schedule_csv(DATA_DIR / "schedule_prog2.csv") or _P2_FALLBACK
    return {
        "prog1": {
            "label": "Prog 1 — DDK2/DDH7/DDK9",
            "freqs": "4583 / 7646 / 10100.8 kHz",
            "shift": "450 Hz", "baud": "50 baud",
            "note":  "RTTY450 profile",
            "schedule": p1,
        },
        "prog2": {
            "label": "Prog 2 — DDH9/DDH8 (HF)",
            "freqs": "11039 / 14467.3 kHz",
            "shift": "450 Hz", "baud": "50 baud",
            "note":  "HF only — DDH47 @ 147.3 kHz uses RTTY LW profile",
            "schedule": p2,
        },
    }


# Minimal fallbacks so the UI never breaks without CSV files
_P1_FALLBACK = [
    (   0,  5, "Sturmwarnungen Deutsche Bucht/Ostsee/Küste", "WODL45"),
    (   5, 15, "Seewetterbericht Nord- und Ostsee", "FQEN70"),
    (  20, 10, "Seewetterbericht Deutsche Küste", "FQEN71"),
]
_P2_FALLBACK = [
    (   0,  5, "Sturmwarnungen Deutsche Bucht/Ostsee/Küste", "WODL45"),
    (   5, 15, "Seewetterbericht Nord- und Ostsee", "FQEN50"),
    (  20, 10, "Seewetterbericht Deutsche Küste", "FQEN51"),
]

# Loaded at startup; hot-reloadable via POST /api/reload_schedules
DWD_PROGRAMMES: dict = _load_all_schedules()
schedule_prog: dict[str, str] = {"name": "prog2"}


def get_schedule_now(prog_name: str = "prog2") -> dict:
    prog     = DWD_PROGRAMMES.get(prog_name, DWD_PROGRAMMES["prog2"])
    sched    = sorted(prog["schedule"], key=lambda x: x[0])
    now      = datetime.now(timezone.utc)
    now_min  = now.hour * 100 + now.minute
    extended = sched + [(e[0]+2400,)+e[1:] for e in sched[:6]]

    prev_entry = current = next_entry = None
    elapsed = remaining = None

    for i, entry in enumerate(extended):
        e_start = entry[0]; e_end = e_start + entry[1]
        now_cmp = now_min if e_start < 2400 else now_min + 2400
        if e_start <= now_cmp < e_end:
            current    = entry
            elapsed    = now_cmp - e_start
            remaining  = e_end - now_cmp
            prev_entry = extended[i-1] if i > 0 else None
            next_entry = extended[i+1] if i+1 < len(extended) else None
            break
        elif now_cmp < e_start:
            prev_entry = extended[i-1] if i > 0 else None
            next_entry = entry
            remaining  = e_start - now_cmp
            break

    def fmt(entry, extra=None):
        if entry is None: return None
        hhmm = entry[0] % 2400; hh, mm = divmod(hhmm, 100)
        total_end = hh * 60 + mm + entry[1]
        eh, em = divmod(total_end % (24*60), 60)
        d = {"time": f"{hh:02d}:{mm:02d}", "end_time": f"{eh:02d}:{em:02d}",
             "duration": entry[1], "desc": entry[2], "wmo": entry[3]}
        if extra: d.update(extra)
        return d

    return {
        "prog":       prog_name,
        "prog_label": prog["label"],
        "prog_freqs": prog["freqs"],
        "prog_note":  prog["note"],
        "prev":       fmt(prev_entry),
        "current":    fmt(current, {"elapsed": elapsed, "remaining": remaining}),
        "next":       fmt(next_entry, {"starts_in": remaining if not current else None}),
        "utc_now":    f"{now.hour:02d}:{now.minute:02d}:{now.second:02d}",
        # Full list for the timeline strip in the UI
        "schedule":   [fmt(e) for e in sched],
    }


# ══════════════════════════════════════════════════════════════════════════════
# MESSAGE BOUNDARY EXTRACTION
# ══════════════════════════════════════════════════════════════════════════════

_PREAMBLE_CHARS  = frozenset('RYCQ \r\n\t')
_PARTIAL_NNNN_RE = re.compile(r'NNNN|NNN[N\s]|NNN$')
_FUZZY_ZCZC_RE   = re.compile(r'[A-Z]CZC|Z[A-Z]ZC|ZC[A-Z]C|ZCZ[A-Z]')
_REAL_CONTENT_RE = re.compile(
    r'FORECAST|WEATHER|WARNING|ISSUED|BULLETIN|SYNOP|BBXX|'
    r'WIND|RAIN|SNOW|VISIBILITY|PRESSURE|METRES|METERS|'
    r'SEEWETTER|VORHERSAGE|WARNUNG', re.IGNORECASE)


def _is_preamble_noise(text: str) -> bool:
    snippet = text[:PREAMBLE_INSPECT_LEN].upper()
    if not snippet: return False
    return sum(1 for c in snippet if c in _PREAMBLE_CHARS) / len(snippet) >= PREAMBLE_NOISE_THRESHOLD


def _is_interstitial_noise(text: str) -> bool:
    snippet = text[:400].upper()
    if not snippet: return False
    has_cq   = bool(re.search(r'CQ\s+CQ', snippet))
    has_ryry = bool(re.search(r'(RYRY){3,}|RY{6,}', snippet))
    has_real = bool(_REAL_CONTENT_RE.search(snippet))
    return (has_cq or has_ryry) and not has_real


def _find_next_zczc(buffer: str, after: int) -> int:
    exact   = buffer.find("ZCZC", after)
    fuzzy_m = _FUZZY_ZCZC_RE.search(buffer, after)
    fuzzy   = fuzzy_m.start() if fuzzy_m else -1
    if exact == -1 and fuzzy == -1: return -1
    if exact == -1: return fuzzy
    if fuzzy == -1: return exact
    return min(exact, fuzzy)


def extract_messages(buffer: str) -> tuple[list[str], str]:
    messages: list[str] = []
    while True:
        exact_start = buffer.find("ZCZC")
        fuzzy_m     = _FUZZY_ZCZC_RE.search(buffer)
        fuzzy_start = fuzzy_m.start() if fuzzy_m else -1

        if exact_start == -1 and fuzzy_start == -1:
            buffer = buffer[-8:] if len(buffer) > 8 else buffer
            break
        elif exact_start == -1: start = fuzzy_start
        elif fuzzy_start == -1: start = exact_start
        else:                   start = min(exact_start, fuzzy_start)

        after  = buffer[start + 4:]
        nl     = after.find('\n')
        body_t = after[nl+1:] if nl != -1 else after
        if _is_preamble_noise(body_t):
            buffer = buffer[start + 4:]
            continue

        nnnn_pos  = buffer.find("NNNN", start + 4)
        next_zczc = _find_next_zczc(buffer, start + 4)

        if next_zczc != -1 and (nnnn_pos == -1 or next_zczc < nnnn_pos):
            if _is_interstitial_noise(buffer[start + 4:next_zczc]):
                buffer = buffer[next_zczc:]
            else:
                msg = buffer[start:next_zczc].strip()
                if len(msg) >= MSG_MIN_CHARS:
                    messages.append(msg + "\n[NNNN MISSING — truncated at next ZCZC]")
                buffer = buffer[next_zczc:]
            continue

        if nnnn_pos != -1:
            msg = buffer[start:nnnn_pos + 4].strip()
            if len(msg) >= MSG_MIN_CHARS:
                messages.append(msg)
            buffer = buffer[nnnn_pos + 4:]
            continue

        if len(buffer) - start > MSG_MAX_CHARS:
            tail = buffer[start + MSG_MAX_CHARS - 20:]
            pm   = _PARTIAL_NNNN_RE.search(tail)
            end  = start + MSG_MAX_CHARS - 20 + pm.end() if pm else start + MSG_MAX_CHARS
            msg  = buffer[start:end].strip()
            if len(msg) >= MSG_MIN_CHARS:
                messages.append(msg + "\n[NNNN MISSING — forced end]")
            buffer = buffer[end:]
            continue

        tail_check = buffer[max(start, len(buffer) - 8):]
        if _PARTIAL_NNNN_RE.search(tail_check):
            msg = buffer[start:].strip()
            if len(msg) >= MSG_MIN_CHARS:
                messages.append(msg + "\n[NNNN PARTIAL]")
            buffer = ""
            continue

        break
    return messages, buffer


# ══════════════════════════════════════════════════════════════════════════════
# CARRIER NOISE STRIPPING
# ══════════════════════════════════════════════════════════════════════════════

_RY_CHARS = frozenset('RY')


def _ryry_ratio(line: str) -> float:
    clean = re.sub(r'[\r\n\t ]', '', line.upper())
    return sum(1 for c in clean if c in _RY_CHARS) / len(clean) if clean else 0.0


def strip_carrier_noise(text: str) -> str:
    def is_ryry_line(l):
        c = re.sub(r'[\r\n\t ]', '', l.upper())
        return len(c) >= 8 and _ryry_ratio(l) >= 0.55
    def is_cq_line(l):
        return bool(re.search(r'C[QG]\s*C[QG]', l, re.I))
    def is_freq_line(l):
        return len(re.findall(r'KH[ZZ]', l, re.I)) >= 2 or bool(re.search(r'FR[A-Z]{0,10}ENCI', l, re.I))

    raw    = re.split(r'(\r?\n)', text)
    parts  = raw[::2]; seps = raw[1::2]
    remove = [False] * len(parts)
    for i, line in enumerate(parts):
        if is_ryry_line(line):
            remove[i] = True
            for j in range(max(0, i - 2), i):
                if is_cq_line(parts[j]) or is_freq_line(parts[j]):
                    remove[j] = True

    result = []
    for i, (line, drop) in enumerate(zip(parts, remove)):
        result.append('' if drop else line)
        if i < len(seps): result.append(seps[i])
    return re.sub(r'(\r?\n){3,}', '\r\n\r\n', ''.join(result)).strip()


# ══════════════════════════════════════════════════════════════════════════════
# LIVE DECODE — SSE fan-out
# ══════════════════════════════════════════════════════════════════════════════

_sse_lock    = threading.Lock()
_sse_clients: list[queue.Queue] = []
_live_lock   = threading.Lock()
_live_buffer = collections.deque(maxlen=200)


def live_push(text: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    with _live_lock:
        _live_buffer.append((ts, text))
    payload = json.dumps({"ts": ts, "text": text})
    dead: list[queue.Queue] = []
    with _sse_lock:
        for q in _sse_clients:
            try:    q.put_nowait(payload)
            except queue.Full: dead.append(q)
        for q in dead: _sse_clients.remove(q)


def live_snapshot() -> dict:
    combined = ''.join(c for _, c in _live_buffer)
    up = combined.upper()
    state = "receiving" if "ZCZC" in up and "NNNN" not in up else \
            "complete"  if "ZCZC" in up else "idle"
    return {"text": combined[-3000:], "state": state}


# ══════════════════════════════════════════════════════════════════════════════
# DATABASE
# ══════════════════════════════════════════════════════════════════════════════

def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE)
    conn.execute('''CREATE TABLE IF NOT EXISTS messages (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp         TEXT,
        msg_type          TEXT,
        profile           TEXT,
        station           TEXT,
        snr               REAL,
        content           TEXT UNIQUE ON CONFLICT IGNORE,
        content_corrected TEXT,
        quality           TEXT)''')
    for col in ("profile TEXT", "station TEXT", "snr REAL",
                "content_corrected TEXT", "quality TEXT", "frequency TEXT",
                "decoded_json TEXT"):
        try:    conn.execute(f"ALTER TABLE messages ADD COLUMN {col}")
        except: pass
    conn.commit()
    return conn


def assess_quality(raw: str) -> str:
    """Return 'good', 'truncated', or 'fragment' based on ZCZC/NNNN presence."""
    # State-machine truncation markers override everything else
    if '[NNNN MISSING' in raw or '[NNNN PARTIAL]' in raw:
        return 'truncated'
    has_zczc = "ZCZC" in raw or bool(_FUZZY_ZCZC_RE.search(raw))
    has_nnnn = bool(_PARTIAL_NNNN_RE.search(raw))
    if has_zczc and has_nnnn:
        return "good"
    if has_zczc:
        return "truncated"
    return "fragment"


# ══════════════════════════════════════════════════════════════════════════════
# BBXX PARSER
# ══════════════════════════════════════════════════════════════════════════════

_WIND_DIRS = {
    "00":"N","01":"N","02":"NNE","03":"NNE","04":"NE","05":"NE",
    "06":"ENE","07":"ENE","08":"E","09":"E","10":"E",
    "11":"ESE","12":"ESE","13":"SE","14":"SE","15":"SE",
    "16":"SSE","17":"SSE","18":"S","19":"S","20":"S",
    "21":"SSW","22":"SSW","23":"SW","24":"SW","25":"SW",
    "26":"WSW","27":"WSW","28":"W","29":"W","30":"W",
    "31":"WNW","32":"WNW","33":"NW","34":"NW","35":"NW",
    "36":"NNW","99":"VAR",
}


def parse_bbxx(content: str) -> dict:
    result: dict = {}
    groups = re.findall(r'\S+', content)
    idx = next((i for i, g in enumerate(groups) if g == 'BBXX'), None)
    if idx is None: return result
    try:
        if idx+1 < len(groups): result['ship_id'] = groups[idx+1]
        if idx+2 < len(groups):
            yy = groups[idx+2]
            if len(yy) == 5 and yy.isdigit():
                result['day'] = int(yy[:2]); result['hour'] = int(yy[2:4])
                result['wind_unit'] = 'knots' if yy[4] in ('3','4') else 'm/s'
        for i, g in enumerate(groups):
            if len(g)==5 and g[:2]=='99' and g[2:].isdigit() and i+1<len(groups):
                lat = int(g[2:5]) / 10; lg = groups[i+1]
                if len(lg)==5 and lg.isdigit():
                    q = int(lg[0]); lon = int(lg[1:5]) / 10
                    if q in (3,5): lat = -lat
                    if q in (5,7): lon = -lon
                    result['lat'] = round(lat,1); result['lon'] = round(lon,1)
                break
        for g in groups:
            if len(g)==5 and g.isdigit():
                dd = int(g[1:3]); ff = int(g[3:5])
                if 0 < dd <= 36 and ff < 99:
                    oktas = ["Clear","1 okta","2 oktas","3 oktas","4 oktas",
                             "5 oktas","6 oktas","7 oktas","Overcast","Obscured"]
                    result['wind_dir']    = _WIND_DIRS.get(g[1:3], f"{dd*10}°")
                    result['wind_speed']  = ff
                    result['cloud_cover'] = oktas[int(g[0])] if int(g[0]) < 10 else "—"
                    break
        for g in groups:
            if len(g)==5 and g[0]=='1' and g[1:].isdigit():
                p = int(g[1:]) / 10
                if 900 < p < 1060: result['pressure_hpa'] = p; break
        for g in groups:
            if len(g)==5 and g[0]=='2' and g[1:].isdigit():
                t = (1 if g[1]=='0' else -1) * int(g[2:]) / 10
                if -50 < t < 50: result['temp_c'] = t; break
        for g in groups:
            if len(g)==5 and g[0]=='6' and g[1:].isdigit():
                tend = {'0':'↑ Rise/fall','1':'↑ Rise/steady','2':'↑ Rising',
                        '3':'↑ Rise unsteady','4':'→ Steady','5':'↓ Fall/rise',
                        '6':'↓ Fall/steady','7':'↓ Falling','8':'↓ Fall unsteady'}
                result['pressure_tendency'] = tend.get(g[1], '—')
                result['pressure_change']   = int(g[2:]) / 10; break
    except Exception:
        pass
    return result


def extract_station(content: str) -> str:
    """Extract the WMO identifier from the message.

    DWD HF RTTY messages have two formats:
      a) 'ZCZC FQEN70'  — WMO code directly on the ZCZC line
      b) 'ZCZC 592'     — sequence number only; WMO code on next line
                          e.g. 'SMEU47 EDZW 131800'

    For NAVTEX: 'ZCZC SA23' — B1+B2+serial, captured as-is.
    Falls back to '—' if nothing found.
    """
    lines = content.split('\n')
    first = lines[0].strip()

    # Case (a): WMO code or NAVTEX identifier directly after ZCZC
    m = re.match(r'ZCZC\s+([A-Z]{2}[A-Z0-9]{2,6})', first)
    if m:
        return m.group(1)

    # Case (b): ZCZC followed by a sequence number — scan next 3 lines
    # for a WMO bulletin header token (2 letters + 2 letters + 2 digits)
    _WMO_HDR = re.compile(r'\b([A-Z]{4}\d{2})\b')
    for line in lines[1:4]:
        m = _WMO_HDR.search(line.strip())
        if m:
            return m.group(1)

    return '—'


# ── WMO type-prefix → msg_type mapping ────────────────────────────────────
_WMO_TYPE_PREFIX: dict[str, str] = {
    'FE': 'FORECAST',   # 5-day medium range
    'FQ': 'FORECAST',   # 2-day short range
    'SI': 'SYNOP',      # synoptic obs 03/09/15/21 UTC
    'SM': 'SYNOP',      # synoptic obs 00/06/12/18 UTC
    'SS': 'SYNOP',      # mobile station reports
    'SX': 'SYNOP',      # various station reports
    'WO': 'WARNING',    # weather warnings
    'WW': 'WARNING',    # warnings + actual obs
    'NO': 'RTTY',       # notes / unclassified
}


def _lookup_schedule_wmo(ts: str, freq_tag: str) -> str | None:
    """Return the WMO code of the schedule slot active at timestamp *ts*.

    *ts* is 'YYYY-MM-DD HH:MM:SS' UTC.
    *freq_tag* is one of: rtty_prog1, rtty_prog2, rtty_lw, navtex_518, navtex_490.
    Returns None if the schedule is empty or no slot matches.
    """
    prog_name = "prog2" if freq_tag == "rtty_prog2" else "prog1"
    prog      = DWD_PROGRAMMES.get(prog_name)
    if not prog:
        return None
    sched = sorted(prog["schedule"], key=lambda x: x[0])
    if not sched:
        return None

    # Parse UTC minute-of-day from timestamp
    try:
        hh, mm = int(ts[11:13]), int(ts[14:16])
    except (IndexError, ValueError):
        return None
    utc_min = hh * 60 + mm

    # Find exact covering slot
    for start_hhmm, duration, _desc, wmo in sched:
        sm = (start_hhmm // 100) * 60 + (start_hhmm % 100)
        em = sm + duration
        if em > 1440:                           # overnight wrap
            if utc_min >= sm or utc_min < em - 1440:
                return wmo
        else:
            if sm <= utc_min < em:
                return wmo

    # No exact match — return closest preceding slot (best-effort)
    best_wmo, best_diff = None, 9999
    for start_hhmm, _dur, _desc, wmo in sched:
        sm   = (start_hhmm // 100) * 60 + (start_hhmm % 100)
        diff = utc_min - sm
        if diff < 0:
            diff += 1440
        if diff < best_diff:
            best_diff, best_wmo = diff, wmo
    return best_wmo


def detect_message_type(content: str, profile: str = "",
                        freq_tag: str = "", ts: str = "") -> str:
    """Determine message type, preferring schedule-derived WMO over keyword scan.

    Priority:
      1. NAVTEX profile → always NAVTEX
      2. BBXX in content → always BBXX (structurally unambiguous)
      3. Schedule lookup via timestamp + freq_tag → WMO prefix → type
      4. Keyword fallback (legacy / edge cases)
    """
    if profile == "navtex":
        return "NAVTEX"

    c = content.upper()

    # BBXX is structurally unambiguous — keep content-based detection
    if 'BBXX' in c:
        return 'BBXX'

    # Schedule-based lookup (primary path for DWD RTTY)
    if freq_tag and ts:
        wmo = _lookup_schedule_wmo(ts, freq_tag)
        if wmo and len(wmo) >= 2:
            mtype = _WMO_TYPE_PREFIX.get(wmo[:2].upper())
            if mtype:
                return mtype

    # WMO header in message content — reliable for SYNOP/AAXX bulletins
    # where the identifier appears explicitly (e.g. 'SMEU47 EDZW ...')
    _wmo_hdr = re.search(r'\b([A-Z]{4}\d{2})\b', content[:200])
    if _wmo_hdr:
        mtype = _WMO_TYPE_PREFIX.get(_wmo_hdr.group(1)[:2].upper())
        if mtype:
            return mtype

    # Keyword fallback — covers missing schedule data or LW / non-DWD content
    if any(x in c for x in ('SEEWETTERBERICHT', 'SEA WEATHER', 'COASTAL FORECAST',
                             'VORHERSAGE', 'FORECAST')):
        return 'FORECAST'
    if any(x in c for x in ('WARNING', 'WARNUNG', 'GALE', 'STURM', 'STORM')):
        return 'WARNING'
    if any(x in c for x in ('SYNOP', 'BBXX')):
        return 'SYNOP'
    if any(x in c for x in ('ICE', 'EIS', 'ICING')):
        return 'ICE'
    if 'NAVTEX' in c:
        return 'NAVTEX'
    return 'RTTY'


# ══════════════════════════════════════════════════════════════════════════════
# PROFILE SWITCHING
# ══════════════════════════════════════════════════════════════════════════════

def switch_profile(profile_name: str) -> tuple[bool, str]:
    if profile_name not in PROFILES:
        return False, f"Unknown profile: {profile_name}"
    profile = PROFILES[profile_name]
    try:
        # systemd Conflicts= handles stopping the current service automatically;
        # TimeoutStopSec=5 on all profiles ensures it resolves within 5 s.
        subprocess.run(["sudo", "systemctl", "start", profile["service"]],
                       capture_output=True, timeout=30)

        # Poll until FLdigi XML-RPC responds (up to 30 s), then set carrier immediately.
        # Use a short per-attempt timeout so each failed probe takes ~1 s, not RPC_TIMEOUT (8 s).
        socket.setdefaulttimeout(1)
        server = xmlrpc.client.ServerProxy(RPC_URL, allow_none=True)
        modem = None
        for _ in range(30):
            try:
                modem = server.modem.get_name()
                break
            except Exception:
                time.sleep(0.5)
        socket.setdefaulttimeout(RPC_TIMEOUT)  # restore normal timeout
        if modem is None:
            raise Exception("FLdigi did not respond within 30 s")
        # Wait for the carrier to settle at the expected value — this is the signal that
        # the modem has finished initialising and applied its saved config. For RTTY this
        # is near-instant; NAVTEX takes a few seconds longer. Force-set after 10 s if it
        # still hasn't reached the expected value (e.g. config was manually changed).
        expected = profile["carrier"]
        for _ in range(20):
            try:
                if int(server.modem.get_carrier()) == expected:
                    break
            except Exception:
                pass
            time.sleep(0.5)
        else:
            try:
                server.modem.set_carrier(expected)
            except Exception:
                pass
        active_profile["name"] = profile_name
        return True, f"Switched to {profile['label']} · modem: {modem}"
    except Exception as exc:
        return False, str(exc)


def get_active_profile() -> str:
    for key, p in PROFILES.items():
        try:
            r = subprocess.run(["systemctl", "is-active", p["service"]],
                               capture_output=True, text=True, timeout=5)
            if r.stdout.strip() == "active":
                return key
        except Exception:
            pass
    return "rtty450"


# ══════════════════════════════════════════════════════════════════════════════
# POLLING LOOP
# ══════════════════════════════════════════════════════════════════════════════

def poll_and_process() -> None:
    conn = init_db()
    enrich_lexicon_from_db(conn)
    buffer = ""
    consecutive_errors = 0
    socket.setdefaulttimeout(RPC_TIMEOUT)
    server = xmlrpc.client.ServerProxy(RPC_URL, allow_none=True)
    _log.info(f"WeatherPi started — polling every {POLL_INTERVAL}s · web UI on :{WEB_PORT}")

    while True:
        try:
            ts       = datetime.now(timezone.utc).strftime("%H:%M:%S")
            modem    = server.modem.get_name()
            raw      = server.rx.get_data()
            new_text = raw.data.decode("ascii", errors="replace")

            if new_text:
                buffer += new_text
                live_push(new_text)
                _log.debug(f"{modem} +{len(new_text)}ch buf={len(buffer)}")
            else:
                _log.debug(f"{modem} idle")

            messages, buffer = extract_messages(buffer)
            for msg in messages:
                now          = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                current_prof = get_active_profile()   # systemctl ground truth
                freq_tag     = active_frequency["tag"]
                mtype        = detect_message_type(msg, current_prof, freq_tag, now)
                station      = extract_station(msg)
                quality      = assess_quality(msg)
                msg          = strip_carrier_noise(msg)
                if quality == 'good':
                    msg = strip_display_markers(msg)
                corrected    = autocorrect_message(msg)
                corrections  = corrected != msg if corrected else False
                decoded_json = json.dumps(_decode_msg(msg)) if _decode_msg else None
                conn.execute(
                    "INSERT OR IGNORE INTO messages "
                    "(timestamp,msg_type,profile,station,snr,content,content_corrected,quality,frequency,decoded_json) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (now, mtype, current_prof, station, None, msg, corrected, quality, freq_tag, decoded_json))
                conn.commit()
                _log.info(f"STORED {mtype} ({current_prof}) {station} "
                          f"[{quality}] [{freq_tag}]: "
                          f"{msg[:60].replace(chr(10),' ')}…")
                if corrections:
                    _log.info(f"Autocorrect applied to {mtype}/{station or '—'}")
                if decoded_json:
                    try:
                        _log.info(f"Decoded: {json.loads(decoded_json).get('type','?')}")
                    except Exception:
                        pass
                dlog(f"MSG RECEIVED  profile={current_prof} type={mtype} "
                     f"station={station} quality={quality} freq={freq_tag} len={len(msg)}")
                dlog(f"MSG CONTENT   {msg[:120].replace(chr(10), ' ')}")
                dlog(f"─" * 60)

            if len(buffer) > 30_000:
                buffer = buffer[-25_000:]
            consecutive_errors = 0

        except xmlrpc.client.Fault as exc:
            _log.warning(f"RPC fault {exc.faultCode}: {exc.faultString}")
            consecutive_errors += 1
        except Exception as exc:
            _log.error(f"{type(exc).__name__} — {exc}")
            consecutive_errors += 1
            time.sleep(min(consecutive_errors * 5, 30))
            socket.setdefaulttimeout(RPC_TIMEOUT)
            server = xmlrpc.client.ServerProxy(RPC_URL, allow_none=True)

        time.sleep(POLL_INTERVAL)


def strip_display_markers(text: str) -> str:
    """Remove ZCZC/NNNN framing from display text.
    - 'ZCZC XAnn' NAVTEX header line → keep only 'XAnn' (identifier stays, keyword goes)
    - 'ZCZC 699' RTTY sequence header line → drop entire line
    - Bare 'NNNN' terminator lines → removed
    - '[NNNN MISSING…]' / '[NNNN PARTIAL]' state-machine notes → kept
    """
    lines_out = []
    for line in text.replace('\r', '').split('\n'):
        stripped = line.strip()
        # NAVTEX style: 'ZCZC SA23' → keep just the identifier
        m = re.match(r'ZCZC\s+([A-Z]{2}\d{2,3})', stripped)
        if m:
            lines_out.append(m.group(1))
            continue
        # RTTY style: 'ZCZC 699', 'ZCZC107', 'ZCZCLPIQ' etc. → drop entirely
        if stripped.startswith('ZCZC'):
            continue
        # Drop bare NNNN terminator lines (but not state-machine notes)
        if stripped == 'NNNN':
            continue
        lines_out.append(line)
    return '\n'.join(lines_out)


# ══════════════════════════════════════════════════════════════════════════════
# FLASK APP
# ══════════════════════════════════════════════════════════════════════════════

app = Flask(__name__, template_folder=str(_BASE_DIR / "templates"))


@app.route("/")
def index():
    sel_type    = request.args.get("type","")
    sel_station = request.args.get("station","")
    sel_from    = request.args.get("from_date","")
    sel_to      = request.args.get("to_date","")

    conn  = sqlite3.connect(DB_FILE)
    where, params = [], []
    if sel_type:    where.append("msg_type=?");   params.append(sel_type)
    if sel_station: where.append("station=?");    params.append(sel_station)
    if sel_from:    where.append("timestamp>=?"); params.append(sel_from)
    if sel_to:      where.append("timestamp<=?"); params.append(sel_to+" 23:59:59")
    wc = ("WHERE " + " AND ".join(where)) if where else ""

    # Fetch NAVTEX and RTTY rows separately so each tab gets its full quota
    navtex_filter = ("WHERE (profile='navtex' OR msg_type='NAVTEX')"
                     + (" AND " + " AND ".join(where) if where else ""))
    rtty_filter   = ("WHERE (profile!='navtex' AND msg_type!='NAVTEX')"
                     + (" AND " + " AND ".join(where) if where else ""))

    raw_navtex = conn.execute(
        f"SELECT id,timestamp,msg_type,profile,station,snr,content,content_corrected,quality,frequency,decoded_json "
        f"FROM messages {navtex_filter} ORDER BY id DESC LIMIT 500", params).fetchall()
    raw_rtty = conn.execute(
        f"SELECT id,timestamp,msg_type,profile,station,snr,content,content_corrected,quality,frequency,decoded_json "
        f"FROM messages {rtty_filter} ORDER BY id DESC LIMIT 500", params).fetchall()
    raw = raw_navtex + raw_rtty

    total = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    msg_types = [r[0] for r in conn.execute("SELECT DISTINCT msg_type FROM messages ORDER BY msg_type")]
    stations  = [r[0] for r in conn.execute(
        "SELECT DISTINCT station FROM messages WHERE station!='—' ORDER BY station")]
    conn.close()

    rows = []
    for mid,ts,mtype,profile,station,snr,content,corrected,quality,frequency,decoded_json in raw:
        safe_content = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', content or '')
        display = corrected if corrected else autocorrect_message(safe_content)
        display = strip_display_markers(display)
        display = display.replace('\r\n', '\n').replace('\r', '\n')
        lines   = [l.strip() for l in display.split('\n') if l.strip()]
        preview = ' · '.join(lines[:2])[:220]
        # Legacy BBXX fallback for rows without decoded_json
        if not decoded_json and mtype == 'BBXX':
            decoded_json = json.dumps({"type": "BBXX", "stations": [], "legacy": True})
        stn = station or ""
        rows.append(dict(
            id=mid, timestamp=ts, msg_type=mtype, profile=profile or "—",
            station=stn or "—", snr=snr, content=safe_content,
            display=display,
            content_escaped=display.replace("'","&#39;").replace('"','&quot;'),
            preview=preview, bbxx_json=decoded_json or '{}',
            quality=quality or "unknown", frequency=frequency or "",
            has_decoded=bool(decoded_json),
            tt=stn[:2] if len(stn) >= 4 else "",
            aa=stn[2:4] if len(stn) >= 4 else ""))

    msg_json = json.dumps({str(r['id']): r['display'] for r in rows}
                          ).replace('</script>', '<\\/script>').replace('<!--', '<\\!--')
    return render_template("index.html",
        rows=rows, total=total, msg_types=msg_types, stations=stations,
        sel_type=sel_type, sel_station=sel_station, sel_from=sel_from, sel_to=sel_to,
        profiles=PROFILES, active=get_active_profile(),
        msg_json=msg_json)


_PROFILE_DEFAULT_FREQ = {
    "navtex":  "navtex_518",
    "rtty450": "rtty_prog1",
    "rtty85":  "rtty_lw",
}

@app.route("/switch/<profile_name>", methods=["POST"])
def switch(profile_name):
    # Run synchronously so page reloads only after switch completes
    ok, message = switch_profile(profile_name)
    if ok and profile_name in _PROFILE_DEFAULT_FREQ:
        active_frequency["tag"] = _PROFILE_DEFAULT_FREQ[profile_name]
    return jsonify({"ok": ok, "message": message})


@app.route("/api/schedule")
def api_schedule():
    return jsonify(get_schedule_now(request.args.get("prog", schedule_prog["name"])))


@app.route("/api/decoded/<int:mid>")
def api_decoded(mid):
    """Return decoded_json for a message, or decode on-the-fly if missing."""
    conn = sqlite3.connect(DB_FILE)
    row  = conn.execute(
        "SELECT decoded_json, content FROM messages WHERE id=?", (mid,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "not found"}), 404
    decoded_json, content = row
    if decoded_json:
        return jsonify(json.loads(decoded_json))
    # On-the-fly decode for rows ingested before this feature
    if _decode_msg and content:
        safe = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', content)
        return jsonify(_decode_msg(safe))
    return jsonify({"error": "decoder unavailable"}), 503


@app.route("/api/set_prog", methods=["POST"])
def api_set_prog():
    prog = request.json.get("prog", "prog2")
    if prog in DWD_PROGRAMMES:
        schedule_prog["name"] = prog
    return jsonify({"ok": True, "prog": schedule_prog["name"]})


@app.route("/api/reload_schedules", methods=["POST"])
def api_reload_schedules():
    """Hot-reload CSV files without restarting the daemon."""
    global DWD_PROGRAMMES
    DWD_PROGRAMMES = _load_all_schedules()
    return jsonify({"ok": True,
                    "prog1": len(DWD_PROGRAMMES["prog1"]["schedule"]),
                    "prog2": len(DWD_PROGRAMMES["prog2"]["schedule"])})


@app.route("/api/live_stream")
def api_live_stream():
    client_q: queue.Queue = queue.Queue(maxsize=200)

    def generate():
        with _sse_lock:
            _sse_clients.append(client_q)
        try:
            snap = live_snapshot()
            yield f"data: {json.dumps({'type':'init','text':snap['text'],'state':snap['state']})}\n\n"
            while True:
                try:
                    payload = client_q.get(timeout=20)
                    inner   = json.loads(payload)
                    inner["type"] = "chunk"
                    yield f"data: {json.dumps(inner)}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        except GeneratorExit:
            pass
        finally:
            with _sse_lock:
                try:    _sse_clients.remove(client_q)
                except: pass

    return Response(stream_with_context(generate()), mimetype="text/event-stream",
                    headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})


@app.route("/api/status")
def api_status():
    try:
        socket.setdefaulttimeout(3)
        xmlrpc.client.ServerProxy(RPC_URL, allow_none=True).modem.get_name()
        ok = True
    except Exception:
        ok = False
    total = sqlite3.connect(DB_FILE).execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    return jsonify({"ok": ok, "total": total,
                    "active": PROFILES.get(get_active_profile(), {}).get("label", "unknown")})


@app.route("/api/delete/<int:msg_id>", methods=["DELETE"])
def api_delete(msg_id):
    try:
        conn = sqlite3.connect(DB_FILE)
        conn.execute("DELETE FROM messages WHERE id=?", (msg_id,))
        conn.commit(); conn.close()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/delete_all", methods=["DELETE"])
def api_delete_all():
    """Delete every message in the database."""
    try:
        conn = sqlite3.connect(DB_FILE)
        n = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        conn.execute("DELETE FROM messages")
        conn.commit(); conn.close()
        return jsonify({"ok": True, "deleted": n})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/delete_older", methods=["DELETE"])
def api_delete_older():
    """Delete messages older than `days` days.  JSON body: {"days": N}"""
    try:
        days   = int(request.json.get("days", 7))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        conn   = sqlite3.connect(DB_FILE)
        n      = conn.execute("SELECT COUNT(*) FROM messages WHERE timestamp < ?",
                              (cutoff,)).fetchone()[0]
        conn.execute("DELETE FROM messages WHERE timestamp < ?", (cutoff,))
        conn.commit(); conn.close()
        return jsonify({"ok": True, "deleted": n, "cutoff": cutoff})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/set_frequency/<tag>", methods=["POST"])
def api_set_frequency(tag):
    """Set the active frequency tag (navtex_518 / navtex_490 / rtty_prog1 / rtty_prog2 / rtty_lw)."""
    if tag not in FREQUENCY_LABELS:
        return jsonify({"ok": False, "error": f"Unknown frequency tag: {tag}"}), 400
    active_frequency["tag"] = tag
    info = FREQUENCY_LABELS[tag]
    dlog(f"FREQUENCY SET  tag={tag}  label={info['label']}")
    return jsonify({"ok": True, "tag": tag, "label": info["label"],
                    "instruction": info["instruction"]})


@app.route("/api/corpus_words")
def api_corpus_words():
    return jsonify({"base_count": len(_MARITIME_BASE), "corpus_count": len(_corpus_words),
                    "total": len(_runtime_lexicon), "corpus_words": sorted(_corpus_words)})


@app.route("/api/enrich_lexicon", methods=["POST"])
def api_enrich_lexicon():
    conn = sqlite3.connect(DB_FILE)
    enrich_lexicon_from_db(conn)
    conn.close()
    return jsonify({"ok": True, "total": len(_runtime_lexicon), "corpus": len(_corpus_words)})


# ══════════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(
        target=app.run,
        kwargs={"host": "0.0.0.0", "port": WEB_PORT, "debug": False, "use_reloader": False, "threaded": True},
        daemon=True,
    ).start()
    poll_and_process()