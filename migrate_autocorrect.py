#!/usr/bin/env python3
"""
One-shot migration: apply autocorrection to all existing DB rows
where content_corrected is NULL.

Run once:
    python3 migrate_autocorrect.py

Safe to re-run — only touches NULL rows.
"""

import sqlite3
import re
import sys

DB_FILE = "/home/pi/navtex_messages.db"

# ── Maritime word list (from YaND LEX.ABS) ───────────────────────────────────
MARITIME_WORDS = set([
    "AALAND", "AALBORG", "AARSLEFF", "ABANDONED", "ABATING", "ABOUT", "ABOVE", "ACCOMPANIED",
    "ACCORDING", "ACROSS", "ACTION", "ACTIONS", "ACTIVATED", "ACTIVITES", "ACTIVITY", "ADALAR",
    "ADDITIONAL", "ADDRESSEES", "ADELAIDE", "ADEQUATE", "ADING", "ADJACENT", "ADLERGRUND", "ADRIATIC",
    "ADRIFT", "ADVISE", "ADVISED", "ADVISORIES", "ADVISORY", "AEGEAN", "AEMET", "AFETY",
    "AFFECT", "AFFECTED", "AFFECTING", "AFRICAN", "AFTER", "AFTERNOON", "AGAIN", "AGAINST",
    "AGENCY", "AHEAD", "AIGAIO", "AKEN", "AKOS", "ALAND", "ALARMS", "ALASKA",
    "ALBANS", "ALBORAN", "ALERT", "ALGER", "ALGERIAN", "ALGIERS", "ALLOWED", "ALLS",
    "ALMOST", "ALONG", "ALPHA", "ALTAIR", "ALTHOUGH", "ALWAYS", "AMADEUS", "AMBER",
    "AMERICA", "AMERICAN", "AMMUNITION", "AMSTERDAM", "ANCHOR", "ANCHORAGE", "ANCHORING", "ANDAMAN",
    "ANDROS", "ANGOLA", "ANNABA", "ANOTHER", "ANSWERING", "ANTALYA", "ANTICLOCKWISE", "ANTICOSTI",
    "APART", "APPRECIATED", "APPROACH", "APPROACHES", "APPROACHING", "APPROX", "APPROXIMATELY", "APRIL",
    "ARABIAN", "ARCHEOLOGICAL", "ARCHIPELAGO", "ARCTIC", "AREAS", "ARENA", "ARKHANGELSK", "ARMBAGEN",
    "AROUND", "ARRIVAL", "ARRIVE", "ARRIVING", "ARTINA", "ASCENSION", "ASHDOD", "ASSISTANCE",
    "ASSOCIATED", "ASTRAKAN", "ASTRAKHAN", "ASTREA", "ATHENS", "ATLANTIC", "ATTENDANCE", "ATWOOD",
    "AUGUST", "AUSTRALIA", "AUSTRALIAN", "AUTHORITY", "AUTOMATED", "AUXILIARY", "AVAILABLE", "AVERAGE",
    "AVERAGED", "AVERAGES", "AVOID", "AVURNAV", "AWARE", "AWARENESS", "AZORES", "BACKING",
    "BAFFIN", "BAHAMAS", "BAILEY", "BALEARES", "BALKANS", "BALLS", "BALTIC", "BANDA",
    "BANKS", "BANQUEREAU", "BARBOURS", "BARENTS", "BARGES", "BARNES", "BARROW", "BARRY",
    "BASIN", "BASSURE", "BASSURELLE", "BATHYMETRIC", "BEACH", "BEACON", "BEACONS", "BEAUFORT",
    "BEAUPRE", "BEAUTEMPS", "BECMG", "BECOME", "BECOMES", "BECOMING", "BEFORE", "BEGINNING",
    "BEHALF", "BEHIND", "BEIBU", "BEIJING", "BEING", "BEJAIA", "BELCHER", "BELGIAN",
    "BELLE", "BELOW", "BELTS", "BENGAL", "BERGEN", "BERING", "BERMUDA", "BERNINGUEN",
    "BERTH", "BETWEEN", "BEWARE", "BIDEFORD", "BIGHT", "BISKAY", "BISCAY", "BLACK",
    "BLOCK", "BLOWN", "BOARD", "BOATS", "BODIES", "BODO", "BORE", "BOTH",
    "BOTTLE", "BOTTOM", "BOULOGNE", "BOUND", "BREST", "BRIDGE", "BRIEF", "BRIEFLY",
    "BROKEN", "BUOY", "BUOYS", "CABLES", "CAGLIARI", "CANAKKALE", "CANCEL", "CANCELLED",
    "CANTABRICO", "CARIBBEAN", "CAUSING", "CAUTION", "CAUTIONARY", "CENTRE", "CHANNEL", "CHART",
    "CHARTS", "CHILE", "CHINESE", "CLARITY", "CLEARS", "CLEARING", "CLYDE", "COAST",
    "COASTAL", "COASTGUARD", "COLOUR", "CONSTRUCTION", "CONTINUE", "COORDINATES", "CORAL", "CORNER",
    "CORUNA", "COURSE", "CREWS", "CRIMEA", "CROSSING", "CYCLONIC", "DANGEROUS", "DECEMBER",
    "DECK", "DEEP", "DENMARK", "DEPTH", "DEPTHED", "DEPTHS", "DERELICT", "DRIFTING",
    "DROPPED", "EAST", "EASTERN", "ENGLAND", "ENGLISH", "ESTABLISHED", "ESTUARY", "EXISTS",
    "EXPLOSIVE", "EXPOSED", "FAROE", "FASTNET", "FINLAND", "FIRST", "FISHER", "FITZROY",
    "FOLLOWING", "FORCE", "FORTH", "FORTIES", "FRANCE", "FRIDAY", "GENERAL", "GENTLE",
    "GERMAN", "GERMANY", "GALE", "GUARD", "GUNFLEET", "HAMBURG", "HOURS", "HUMBER",
    "IDENTITY", "IMPORTANT", "INCREASING", "INOPERATIVE", "ISLANDS", "ISLES", "ISSUED", "JOINING",
    "LATER", "LENGTH", "LIGHT", "LIGHTBUOY", "LOSING", "MAINLY", "MESSAGE", "METRES",
    "MIDDAY", "MODERATE", "NAVIGATION", "NAVIGATIONAL", "NETHERLANDS", "NORTH", "NORTHEAST", "NORTHWARDS",
    "OBSTRUCTION", "OFFSHORE", "OPERATIONS", "OTHERWISE", "PASSAGE", "PATROL", "PINNEBERG", "PLATFORM",
    "POSITION", "POSSIBLE", "PRESSURE", "RADIUS", "RANGE", "RECENT", "REDUCED", "REMAINS",
    "REPORT", "RESCUE", "RISING", "SAFETY", "SECTOR", "SEQUENCE", "SERVICE", "SIGNAL",
    "SOUTH", "SOUTHERN", "SPEED", "STORM", "STRAIT", "STRONG", "SWELL", "SYSTEM",
    "TEMPORARY", "THROUGH", "THURSDAY", "TIDAL", "TRAFFIC", "TRANSMISSION", "TUESDAY", "UNLIT",
    "VESSEL", "VISIBILITY", "WARNING", "WEATHER", "WEDNESDAY", "WEST", "WESTERN", "WINDS",
    "WRECK", "YACHTS", "ZONES", "FORECAST", "STATION", "MARITIME", "OFFSHORE", "CURRENT",
    "SHALLOW", "HARBOUR", "HARBOR", "WATERS", "NORDSEE", "OSTSEE", "SEEWETTER", "BERICHT",
    "WEDNESDAY", "MONDAY", "TUESDAY", "FRIDAY", "SATURDAY", "SUNDAY", "THURSDAY", "JANUARY",
    "FEBRUARY", "MARCH", "APRIL", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER",
])

_UMLAUT_MAP = [
    (r'S\?DOSTEUROPAS\b',   'SÜDOSTEUROPAS'),
    (r'S\?DOSTEUROPA\b',    'SÜDOSTEUROPA'),
    (r'S\?DOSTEN\b',        'SÜDOSTEN'),
    (r'S\?DOSTL(ICH\w*)',   r'SÜDÖSTL\1'),
    (r'S\?DOST\b',          'SÜDOST'),
    (r'S\?DL(ICH\w*)',      r'SÜDL\1'),
    (r'S\?DWEST(\w*)',      r'SÜDWEST\1'),
    (r'S\?DOST(\w*)',       r'SÜDOST\1'),
    (r'S\?D\b',             'SÜD'),
    (r'N\?RDL(ICH\w*)',     r'NÖRDL\1'),
    (r'WESTL\?CH(\w*)',     r'WESTLICH\1'),
    (r'OSTL\?CH(\w*)',      r'ÖSTLICH\1'),
    (r'\?BERGANG(\w*)',     r'ÜBERGANG\1'),
    (r'\?BERWIEGEND(\w*)',  r'ÜBERWIEGEND\1'),
    (r'\?BERQUEREN(\w*)',   r'ÜBERQUEREN\1'),
    (r'\?BER\b',            'ÜBER'),
    (r'\?NDERT(\w*)',       r'ÄNDERT\1'),
    (r'\?NDERUNG(\w*)',     r'ÄNDERUNG\1'),
    (r'\?HNLICH(\w*)',      r'ÄHNLICH\1'),
    (r'ST\?RUNG(\w*)',      r'STÖRUNG\1'),
    (r'ST\?RMISCH(\w*)',    r'STÜRMISCH\1'),
    (r'ST\?RM\b',           'STURM'),
    (r'B\?EN\b',            'BÖEN'),
    (r'B\?IGKEIT(\w*)',     r'BÖIGKEIT\1'),
    (r'M\?SSIG(\w*)',       r'MÄSSIG\1'),
    (r'N\?CHST(\w*)',       r'NÄCHST\1'),
    (r'R\?CKSEITE(\w*)',    r'RÜCKSEITE\1'),
    (r'ZUR\?CK(\w*)',       r'ZURÜCK\1'),
    (r'R\?CK(\w*)',         r'RÜCK\1'),
    (r'\bF\?R\b',           'FÜR'),
    (r'GR\?NLAND(\w*)',     r'GRÖNLAND\1'),
    (r'WELLENH\?HE(\w*)',   r'WELLENHÖHE\1'),
    (r'H\?HE(\w*)',         r'HÖHE\1'),
    (r'D\?NUNG(\w*)',       r'DÜNUNG\1'),
    (r'BEW\?LKT(\w*)',      r'BEWÖLKT\1'),
    (r'GEW\?SSER(\w*)',     r'GEWÄSSER\1'),
    (r'K\?STEN(\w*)',       r'KÜSTEN\1'),
    (r'K\?STE\b',           'KÜSTE'),
    (r'KR\?FTIG(\w*)',      r'KRÄFTIG\1'),
    (r'M\?GLICH(\w*)',      r'MÖGLICH\1'),
    (r'TR\?BE(\w*)',        r'TRÜBE\1'),
    (r'FR\?H(\w*)',         r'FRÜH\1'),
    (r'AUFL\?S(\w*)',       r'AUFLÖS\1'),
    (r'VERST\?RK(\w*)',     r'VERSTÄRK\1'),
    (r'ABK\?HL(\w*)',       r'ABKÜHL\1'),
    (r'ERW\?RM(\w*)',       r'ERWÄRM\1'),
    (r'ERH\?HT(\w*)',       r'ERHÖHT\1'),
    (r'SCHL\?SSEL(\w*)',    r'SCHLÜSSEL\1'),
    (r'D\?NN(\w*)',         r'DÜNN\1'),
    (r'BEITR\?G(\w*)',      r'BEITRÄG\1'),
]

def apply_umlaut_fix(text):
    for pattern, replacement in _UMLAUT_MAP:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


def autocorrect_message(text):
    text = apply_umlaut_fix(text)
    CORRUPT = '~\x00\xff'

    def is_corrupt(word):
        return any(c in CORRUPT for c in word)

    def clean_ratio(word):
        bad = sum(1 for c in word if c in CORRUPT)
        return bad / len(word)

    def best_match(corrupted):
        n = len(corrupted)
        if n < 5 or n > 16:
            return None
        if clean_ratio(corrupted) > 0.5:
            return None
        candidates = [w for w in MARITIME_WORDS if len(w) == n]
        scored = []
        for cand in candidates:
            score = 0
            for cc, wc in zip(corrupted.upper(), cand):
                if cc not in CORRUPT:
                    score += 1 if cc == wc else -2
            scored.append((score, cand))
        if not scored:
            return None
        scored.sort(key=lambda x: -x[0])
        best_score = scored[0][0]
        if best_score <= 0:
            return None
        top = [c for s, c in scored if s == best_score]
        return top[0] if len(top) == 1 else '|'.join(top[:4])

    words = re.split(r'(\s+)', text)
    result = []
    for token in words:
        if re.match(r'\s', token) or not token:
            result.append(token)
            continue
        m = re.match(r'^([^A-Za-z~]*)([A-Za-z~]+)([^A-Za-z~]*)$', token)
        if m and is_corrupt(m.group(2)):
            correction = best_match(m.group(2))
            if correction:
                result.append(m.group(1) + '[' + correction + ']' + m.group(3))
            else:
                result.append(token)
        else:
            result.append(token)
    return ''.join(result)


def main():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()

    # Ensure column exists
    try:
        c.execute("ALTER TABLE messages ADD COLUMN content_corrected TEXT")
        conn.commit()
        print("Added content_corrected column.")
    except Exception:
        pass  # already exists

    c.execute("SELECT COUNT(*) FROM messages WHERE content_corrected IS NULL")
    total = c.fetchone()[0]
    print(f"Found {total} rows to correct.")

    if total == 0:
        print("Nothing to do.")
        conn.close()
        return

    c.execute("SELECT id, content FROM messages WHERE content_corrected IS NULL")
    rows = c.fetchall()

    corrected_count = 0
    changed_count   = 0

    for i, (row_id, content) in enumerate(rows):
        corrected = autocorrect_message(content)
        c.execute("UPDATE messages SET content_corrected=? WHERE id=?", (corrected, row_id))
        corrected_count += 1
        if corrected != content:
            changed_count += 1
            # Show first few changes as a sample
            if changed_count <= 5:
                print(f"\n── ID {row_id} — corrections found:")
                # Show only changed lines
                orig_lines = content.split('\n')
                corr_lines = corrected.split('\n')
                for ol, cl in zip(orig_lines, corr_lines):
                    if ol != cl:
                        print(f"  ORIG: {ol.strip()}")
                        print(f"  CORR: {cl.strip()}")

        if (i+1) % 50 == 0 or (i+1) == total:
            conn.commit()
            pct = (i+1)/total*100
            print(f"  Progress: {i+1}/{total} ({pct:.0f}%) — {changed_count} messages corrected so far")
            sys.stdout.flush()

    conn.commit()
    conn.close()
    print(f"\nDone. {corrected_count} rows processed, {changed_count} had corrections applied.")


if __name__ == "__main__":
    main()