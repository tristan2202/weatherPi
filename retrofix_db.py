#!/usr/bin/env python3
"""
retrofix_db.py — Retroactively clean up WeatherPi database messages

Three passes (use --all to run all):
  --carrier      Strip CQ/FREQUENCIES/RYRY carrier noise from raw content
  --boundaries   Re-extract message boundaries (can split merged blobs)
  --autocorrect  Re-run wordlist autocorrect on content_corrected

Run from /home/pi/fldigi-venv:
    python3 retrofix_db.py --all --dry-run --changed   # preview
    python3 retrofix_db.py --all                        # apply

Options:
    --db PATH    path to database (default: /home/pi/navtex_messages.db)
    --dry-run    preview changes, do not write
    --changed    only show messages where something differs
"""

import sys, re, sqlite3, argparse, collections

sys.path.insert(0, '/home/pi/fldigi-venv')
from wordlist import autocorrect_message, enrich_lexicon_from_db

DB_DEFAULT = '/home/pi/navtex_messages.db'

# ── Carrier noise stripping ───────────────────────────────────────────────────

_RY_CHARS = frozenset('RY')

def _ryry_ratio(line):
    clean = re.sub(r'[\r\n\t ]', '', line.upper())
    return sum(1 for c in clean if c in _RY_CHARS) / len(clean) if clean else 0.0

def strip_carrier_noise(text):
    """Remove CQ/FREQUENCIES/RYRY carrier blocks. Lines ≥55% RY chars → stripped."""
    def is_ryry(line):
        clean = re.sub(r'[\r\n\t ]', '', line.upper())
        return len(clean) >= 8 and _ryry_ratio(line) >= 0.55
    def is_cq(line):
        return bool(re.search(r'C[QG]\s*C[QG]', line, re.I))
    def is_freq(line):
        return (len(re.findall(r'KH[ZZ]', line, re.I)) >= 2 or
                bool(re.search(r'FR[A-Z]{0,10}ENCI', line, re.I)))

    raw    = re.split(r'(\r?\n)', text)
    parts  = raw[::2];  seps = raw[1::2]
    remove = [False] * len(parts)
    for i, line in enumerate(parts):
        if is_ryry(line):
            remove[i] = True
            for j in range(max(0, i-2), i):
                if is_cq(parts[j]) or is_freq(parts[j]):
                    remove[j] = True
    result = []
    for i, (line, drop) in enumerate(zip(parts, remove)):
        result.append('' if drop else line)
        if i < len(seps):
            result.append(seps[i])
    cleaned = ''.join(result)
    cleaned = re.sub(r'(\r?\n){3,}', '\r\n\r\n', cleaned)
    return cleaned.strip()

# ── State machine (copy of updated navtex_logger.py logic) ───────────────────

MSG_MAX_CHARS            = 8000
MSG_MIN_CHARS            = 20
PREAMBLE_NOISE_THRESHOLD = 0.60
PREAMBLE_INSPECT_LEN     = 80

_PREAMBLE_CHARS  = frozenset('RYCQ \r\n\t')
_PARTIAL_NNNN_RE = re.compile(r'NNNN|NNN[N\s]|NNN$')
_FUZZY_ZCZC_RE   = re.compile(r'[A-Z]CZC|Z[A-Z]ZC|ZC[A-Z]C|ZCZ[A-Z]')
_REAL_CONTENT_RE = re.compile(
    r'FORECAST|WEATHER|WARNING|ISSUED|BULLETIN|SYNOP|BBXX|'
    r'WIND|RAIN|SNOW|VISIBILITY|PRESSURE|METRES|METERS|'
    r'SEEWETTER|VORHERSAGE|WARNUNG', re.IGNORECASE)

def _is_preamble_noise(text):
    s = text[:PREAMBLE_INSPECT_LEN].upper()
    return bool(s) and sum(1 for c in s if c in _PREAMBLE_CHARS)/len(s) >= PREAMBLE_NOISE_THRESHOLD

def _is_interstitial_noise(text):
    s = text[:400].upper()
    return bool(s) and (re.search(r'CQ\s+CQ',s) or re.search(r'(RYRY){3,}|RY{6,}',s)) \
           and not _REAL_CONTENT_RE.search(s)

def _find_next_zczc(buffer, after):
    e = buffer.find("ZCZC", after)
    fm = _FUZZY_ZCZC_RE.search(buffer, after)
    f = fm.start() if fm else -1
    if e==-1 and f==-1: return -1
    if e==-1: return f
    if f==-1: return e
    return min(e,f)

def extract_messages(buffer):
    messages = []
    while True:
        es = buffer.find("ZCZC")
        fm = _FUZZY_ZCZC_RE.search(buffer)
        fs = fm.start() if fm else -1
        if es==-1 and fs==-1: break
        start = (min(es,fs) if es!=-1 and fs!=-1 else es if fs==-1 else fs)
        after = buffer[start+4:]
        nl = after.find('\n')
        body_t = after[nl+1:] if nl!=-1 else after
        if _is_preamble_noise(body_t):
            buffer = buffer[start+4:]; continue
        nnnn_pos  = buffer.find("NNNN", start+4)
        next_zczc = _find_next_zczc(buffer, start+4)
        if next_zczc!=-1 and (nnnn_pos==-1 or next_zczc<nnnn_pos):
            inter = buffer[start+4:next_zczc]
            if _is_interstitial_noise(inter):
                buffer = buffer[next_zczc:]
            else:
                msg = buffer[start:next_zczc].strip()
                if len(msg)>=MSG_MIN_CHARS:
                    messages.append(msg+"\n[NNNN MISSING — truncated at next ZCZC]")
                buffer = buffer[next_zczc:]
            continue
        if nnnn_pos!=-1:
            msg = buffer[start:nnnn_pos+4].strip()
            if len(msg)>=MSG_MIN_CHARS: messages.append(msg)
            buffer = buffer[nnnn_pos+4:]; continue
        body_len = len(buffer)-start
        if body_len>MSG_MAX_CHARS:
            tail = buffer[start+MSG_MAX_CHARS-20:]
            pm = _PARTIAL_NNNN_RE.search(tail)
            if pm:
                end = start+MSG_MAX_CHARS-20+pm.end()
                msg = buffer[start:end].strip()
            else:
                msg = buffer[start:start+MSG_MAX_CHARS].strip()
            if len(msg)>=MSG_MIN_CHARS:
                messages.append(msg+"\n[NNNN MISSING — forced end]")
            buffer = buffer[start+MSG_MAX_CHARS:]; continue
        tail_check = buffer[max(start,len(buffer)-8):]
        if _PARTIAL_NNNN_RE.search(tail_check):
            msg = buffer[start:].strip()
            if len(msg)>=MSG_MIN_CHARS:
                messages.append(msg+"\n[NNNN PARTIAL]")
            buffer = ""; continue
        break
    return messages, buffer

# ── Classifier helpers ────────────────────────────────────────────────────────

def classify_message(content):
    c = content.upper()
    if re.search(r'\bBBXX\b',c):             return 'BBXX'
    if re.search(r'\bAAXX\b',c):             return 'SYNOP'
    if re.search(r'\bWARN',c):               return 'WARNING'
    if re.search(r'FORECAST|VORHERSAGE',c):  return 'FORECAST'
    if re.search(r'\bSYNOP\b',c):            return 'SYNOP'
    if re.search(r'\bICE\b',c):              return 'ICE'
    return 'RTTY'

def extract_station(content):
    m = re.search(r'[A-Z]{4}\d{2}\s+([A-Z]{4})', content)
    return m.group(1) if m else None

# ── Passes ────────────────────────────────────────────────────────────────────

def pass_carrier(conn, dry_run, show_changed):
    print("\n── PASS 1: Carrier noise stripping ─────────────────────────────")
    rows = conn.execute("SELECT id, content FROM messages").fetchall()
    print(f"Processing {len(rows)} messages...")
    updates = []
    for mid, content in rows:
        if not content: continue
        cleaned = strip_carrier_noise(content)
        if cleaned != content.strip():
            updates.append((mid, cleaned))
            if show_changed or dry_run:
                removed = len(content) - len(cleaned)
                print(f"  ID:{mid}: -{removed} chars")
    print(f"\nCarrier pass: {len(updates)} to update, {len(rows)-len(updates)} unchanged")
    if dry_run or not updates:
        if dry_run: print("[DRY RUN] No changes written.")
        return
    conn.execute("BEGIN")
    for mid, cleaned in updates:
        corrected = autocorrect_message(cleaned)
        conn.execute("UPDATE messages SET content=?, content_corrected=? WHERE id=?",
                     (cleaned, corrected, mid))
    conn.execute("COMMIT")
    print(f"✓ {len(updates)} messages updated")


def pass_boundaries(conn, dry_run, show_changed):
    print("\n── PASS 2: Boundary re-extraction ───────────────────────────────")
    rows = conn.execute(
        "SELECT id, timestamp, profile, snr, content FROM messages ORDER BY id").fetchall()
    print(f"Processing {len(rows)} messages...")
    to_delete, to_insert = [], []
    for mid, ts, profile, snr, content in rows:
        if not content: continue
        msgs, _ = extract_messages(content)
        if len(msgs)==1 and msgs[0].strip()==content.strip(): continue
        to_delete.append(mid)
        if len(msgs)==0:
            if show_changed or dry_run:
                print(f"  ID:{mid} → DELETE (pure noise, {len(content)} chars)")
        else:
            for m in msgs:
                m = strip_carrier_noise(m)
                to_insert.append((ts, classify_message(m), profile,
                                   extract_station(m), snr, m, autocorrect_message(m)))
                if show_changed or dry_run:
                    lines = m.strip().splitlines()
                    print(f"  ID:{mid} → SPLIT: {lines[0][:60]!r}")
    print(f"\nBoundary pass: {len(to_delete)} to delete, {len(to_insert)} to insert")
    if dry_run or (not to_delete and not to_insert):
        if dry_run: print("[DRY RUN] No changes written.")
        return
    conn.execute("BEGIN")
    for mid in to_delete:
        conn.execute("DELETE FROM messages WHERE id=?", (mid,))
    for row in to_insert:
        conn.execute("INSERT OR IGNORE INTO messages "
                     "(timestamp,msg_type,profile,station,snr,content,content_corrected) "
                     "VALUES (?,?,?,?,?,?,?)", row)
    conn.execute("COMMIT")
    print(f"✓ {len(to_delete)} deleted, {len(to_insert)} inserted")


def pass_autocorrect(conn, dry_run, show_changed):
    print("\n── PASS 3: Autocorrect ──────────────────────────────────────────")
    rows = conn.execute("SELECT id, content, content_corrected FROM messages").fetchall()
    print(f"Processing {len(rows)} messages...")
    updated = unchanged = 0
    for mid, content, current in rows:
        if not content: continue
        new = autocorrect_message(content)
        if new != current:
            updated += 1
            if show_changed or dry_run:
                for ol, nl in zip((current or '').splitlines(), new.splitlines()):
                    if ol != nl:
                        print(f"  ID:{mid}  OLD: {ol}")
                        print(f"         NEW: {nl}")
        else:
            unchanged += 1
    print(f"\nAutocorrect: {updated} to update, {unchanged} unchanged")
    if dry_run or updated==0:
        if dry_run: print("[DRY RUN] No changes written.")
        return
    conn.execute("BEGIN")
    for mid, content, _ in rows:
        if content:
            conn.execute("UPDATE messages SET content_corrected=? WHERE id=?",
                         (autocorrect_message(content), mid))
    conn.execute("COMMIT")
    print(f"✓ {updated} messages updated")

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description='Retrofix WeatherPi database')
    p.add_argument('--db',          default=DB_DEFAULT)
    p.add_argument('--dry-run',     action='store_true')
    p.add_argument('--changed',     action='store_true')
    p.add_argument('--carrier',     action='store_true', help='Strip RYRY/CQ/FREQUENCIES blocks')
    p.add_argument('--boundaries',  action='store_true', help='Re-extract message boundaries')
    p.add_argument('--autocorrect', action='store_true', help='Re-run autocorrect')
    p.add_argument('--all',         action='store_true', help='Run all three passes')
    args = p.parse_args()

    do_carrier     = args.carrier     or args.all
    do_boundaries  = args.boundaries  or args.all
    do_autocorrect = args.autocorrect or args.all or (not args.boundaries and not args.carrier)

    conn = sqlite3.connect(args.db)
    total = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    print(f"Database: {args.db}  ({total} messages)")
    if args.dry_run: print("Mode: DRY RUN\n")

    print("Enriching lexicon from DB corpus...")
    enrich_lexicon_from_db(conn)

    if do_carrier:     pass_carrier(conn, args.dry_run, args.changed)
    if do_boundaries:  pass_boundaries(conn, args.dry_run, args.changed)
    if do_autocorrect: pass_autocorrect(conn, args.dry_run, args.changed)

    print("\nDone.")

if __name__ == '__main__':
    main()