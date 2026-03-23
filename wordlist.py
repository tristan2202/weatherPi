"""
wordlist.py — WeatherPi maritime lexicon & autocorrect engine

Contains:
  _MARITIME_BASE   : curated set of known-good uppercase words
  _UMLAUT_MAP      : regex substitutions to restore German umlauts garbled as '?'
  _runtime_lexicon : starts as _MARITIME_BASE, enriched at runtime from DB corpus
  _corpus_words    : words added from DB (for inspection via /api/corpus_words)

  apply_umlaut_fix(text)    → str
  autocorrect_message(text) → str
  enrich_lexicon_from_db(conn)
"""

import re
import collections

# ══════════════════════════════════════════════════════════════════════════════
# BASE LEXICON
# ══════════════════════════════════════════════════════════════════════════════

_MARITIME_BASE: set[str] = {
    # ── Directions ────────────────────────────────────────────────────────────
    "NORTH","SOUTH","EAST","WEST","NORTHEAST","NORTHWEST","SOUTHEAST","SOUTHWEST",
    "NORTHERLY","SOUTHERLY","EASTERLY","WESTERLY","NORTHEASTERLY","NORTHWESTERLY",
    "SOUTHEASTERLY","SOUTHWESTERLY","BACKING","VEERING","CLOCKWISE","ANTICLOCKWISE",
    "NORTHWARD","SOUTHWARD","EASTWARD","WESTWARD",

    # ── Wind ─────────────────────────────────────────────────────────────────
    "WIND","WINDS","GALE","GALES","STORM","STORMS","HURRICANE","SQUALL","SQUALLS",
    "GUSTS","GUST","BREEZE","CALM","FORCE","BEAUFORT","KNOTS","VARIABLE","CYCLONIC",
    "ANTICYCLONIC","STRENGTHENING","WEAKENING","INCREASING","DECREASING","FRESHENING",
    "EASING","SEVERE","VIOLENT","IMMINENT","BECOMING","LOCALLY","OCCASIONALLY",
    "TEMPORARILY","STEADILY","GRADUALLY",

    # ── Weather phenomena ─────────────────────────────────────────────────────
    "RAIN","DRIZZLE","SHOWER","SHOWERS","SNOW","SLEET","HAIL","THUNDERSTORM",
    "THUNDERSTORMS","THUNDER","LIGHTNING","MIST","FOGGY","HAZE","PRECIPITATION",
    "OVERCAST","CLOUDY","SUNNY","DEPRESSION","FRONT","FRONTS","TROUGH","RIDGE",
    "ANTICYCLONE","CYCLONE","OCCLUSION","OCCLUDED","DEEPENING","FILLING","STATIONARY",
    "RAPIDLY","FORECAST","OUTLOOK",

    # ── Sea state ─────────────────────────────────────────────────────────────
    "SWELL","SWELLS","ROUGH","MODERATE","SLIGHT","SMOOTH","PHENOMENAL","CONFUSED",
    "HEAVY","CHOPPY","CURRENT","CURRENTS","TIDAL","SURGE","SURGES","DRIFTING","EDDY",
    "METRES","METERS","FEET","WAVELENGTH",

    # ── Visibility ────────────────────────────────────────────────────────────
    "VISIBILITY","POOR","EXCELLENT","KILOMETRES","MILES","NAUTICAL","DENSE","PATCHY",
    "SHALLOW","ADVECTION","CLEARING","LIFTING","DEVELOPING","EXTENSIVE","REDUCED",
    "IMPROVING","DETERIORATING",

    # ── Pressure ─────────────────────────────────────────────────────────────
    "PRESSURE","MILLIBAR","HECTOPASCAL","RISING","FALLING","STEADY","TENDENCY",
    "GRADIENT","BAROMETER","BAROMETRIC","SECONDARY","WEDGE","CENTRE","CENTRAL",
    "TRACKING",

    # ── European sea areas ────────────────────────────────────────────────────
    "VIKING","FORTIES","CROMARTY","FORTH","TYNE","DOGGER","FISHER","HUMBER","THAMES",
    "DOVER","WIGHT","PORTLAND","PLYMOUTH","BISCAY","FINISTERRE","SOLE","LUNDY",
    "FASTNET","SHANNON","ROCKALL","MALIN","HEBRIDES","BAILEY","FAEROES","FAROES",
    "FAROE","TRAFALGAR","FITZROY","UTSIRE","SKAGERRAK","KATTEGAT","BORNHOLM",
    "GOTLAND","BOTHNIAN","DENMARK","SWEDEN","NETHERLANDS","ENGLISH","CHANNEL",
    "HELGOLAND","TEXEL","TERSCHELLING","BORKUM","SYLT","FLENSBURG",

    # ── Atlantic ──────────────────────────────────────────────────────────────
    "ATLANTIC","TROPICAL","SUBTROPICAL","AZORES","CANARIES","MADEIRA","BERMUDA",
    "SARGASSO","LABRADOR","IRMINGER","NORWEGIAN","GREENLAND","BARENTS","LOFOTEN",

    # ── Mediterranean ─────────────────────────────────────────────────────────
    "MEDITERRANEAN","TYRRHENIAN","ADRIATIC","IONIAN","AEGEAN","ALBORAN","LIGURIAN",
    "BALEARIC","STRAIT","GIBRALTAR","SICILY","MESSINA","LEVANTINE","MARMARA",
    "BOSPHORUS","DARDANELLES","GENOA","NAPLES","VENICE","TRIESTE","PALERMO",
    "BARCELONA","VALENCIA","MARSEILLE","ALGIERS","TUNIS","TRIPOLI","BENGHAZI",
    "ALEXANDRIA","BEIRUT","ISTANBUL","ATHENS","IZMIR","ANTALYA","LIMASSOL",
    "CORSICA","SARDINIA","CAGLIARI",

    # ── German weather vocabulary ─────────────────────────────────────────────
    "SEEWETTER","WARNUNG","WARNUNGEN","STURMWARNUNG","VORHERSAGE","NORDSEE","OSTSEE",
    "DEUTSCHE","BUCHT","WINDRICHTUNG","REGEN","SCHAUER","SCHNEE","NEBEL","DUNST",
    "BEDECKT","WOLKIG","GEWITTER","HAGEL","SICHTWEITE","WELLENHOEHE","SEEGANG",
    "STROEMUNG","GEZEITEN","HOCHDRUCK","KALTFRONT","WARMFRONT","OKKLUSION",
    "HOCHDRUCKGEBIET","ZEITREIHENBERICHT","MITTELFRIST","STATIONSMELDUNG",
    "SCHIFFSWETTER","BOJENMELDUNG","NAUTISCHE","STOERUNG","SENDEPLAN","PROGRAMM",

    # ── SYNOP / bulletin keywords ─────────────────────────────────────────────
    "SYNOP","BBXX","METAR","SIGMET","STATION","OBSERVATION","CORRECTED","AMENDED",
    "CANCEL","ADVISORY","BULLETIN","INTERNATIONAL","METEOROLOGICAL","ORGANISATION",
    "VALID","ISSUED","FORECAST","ANALYSIS","PROGNOSIS","NOTICE","INFORMATION",
    "UPDATE","AMENDMENT","CORRECTION","CANCELLATION","GENERAL","SPECIAL","ROUTINE",
    "URGENT","TRANSMITTED","BROADCAST","ACKNOWLEDGED","TRANSMISSION","SERVICE",
    "RESPONSIBLE","AUTHORITY","HYDROGRAPHICAL","OCEANOGRAPHIC",

    # ── NAVTEX / coastal radio stations ───────────────────────────────────────
    "HAMBURG","BREMEN","PINNEBERG","NORDDEICH","MAASSLUIS","SCHEVENINGEN","OOSTENDE",
    "DUNKERQUE","BREST","NITON","CULLERCOATS","PORTPATRICK","STONEHAVEN","VALENTIA",
    "ILFRACOMBE","FALMOUTH","STOCKHOLM","COPENHAGEN","OSLO","HELSINKI","TALLINN",
    "GDYNIA","ROSTOCK","KIEL","CUXHAVEN","BREMERHAVEN","WILHELMSHAVEN","EMDEN",
    "DELFZIJL","AMSTERDAM","ROTTERDAM","VLISSINGEN","CALAIS","CHERBOURG","BORDEAUX",
    "BILBAO","LISBON","ROME","GENOVA","ANCONA","BRINDISI","DUBROVNIK","NICOSIA",
    "HAIFA","ASHDOD","CASABLANCA","TANGIER","ANKARA",

    # ── Time / calendar ───────────────────────────────────────────────────────
    "MONDAY","TUESDAY","WEDNESDAY","THURSDAY","FRIDAY","SATURDAY","SUNDAY",
    "JANUARY","FEBRUARY","MARCH","APRIL","JUNE","JULY","AUGUST","SEPTEMBER",
    "OCTOBER","NOVEMBER","DECEMBER","TONIGHT","TOMORROW","YESTERDAY","MORNING",
    "AFTERNOON","EVENING","MIDNIGHT","MIDDAY","SUNRISE","SUNSET","HOURS","MINUTES",
    "PERIOD","DURATION","UNTIL","DURING","BETWEEN","SHORTLY","IMMEDIATELY",
    "CURRENTLY","FOLLOWING","SUBSEQUENT","PREVIOUS","EXTENDED",

    # ── Nautical / safety ─────────────────────────────────────────────────────
    "VESSEL","TANKER","CARGO","FERRY","TRAWLER","FISHING","YACHT","LIGHTSHIP",
    "LIGHTHOUSE","BEACON","MARKER","WRECK","OBSTRUCTION","ANCHOR","ANCHORAGE",
    "BERTH","HARBOUR","HARBOR","MARINA","FAIRWAY","TRAFFIC","SEPARATION","SCHEME",
    "POSITION","LATITUDE","LONGITUDE","BEARING","HEADING","DRAFT","PASSAGE",
    "TRANSIT","APPROACH","DEPARTURE","DISTRESS","SAFETY","RESCUE","ASSISTANCE",
    "URGENCY","COASTAL","INSHORE","OFFSHORE","SHOAL","BREAKWATER","SEAWALL",
    "DREDGING","SURVEY","CABLE","PIPELINE","PLATFORM","DRILLING","EXERCISE",
    "OPERATION","MILITARY","RESTRICTED","PROHIBITED","CAUTION","DANGER","FIRING",
    "EXPLOSIVE","MINEFIELD","DERELICT","ADRIFT","CAPSIZED","STRANDED","GROUNDED",
    "COLLISION","AGROUND",

    # ── Miscellaneous observed vocabulary ─────────────────────────────────────
    "AALAND","AALBORG","ABANDONED","ABATING","ACCOMPANIED","ACCORDING","ACTIVATED",
    "ADDITIONAL","ADDRESSEES","ADEQUATE","ADJACENT","ADLERGRUND","ADVISE","ADVISED",
    "ADVISORIES","AEGEAN","AEMET","AFFECTING","AGENCY","AIGAIO","ALAND","ALARMS",
    "ALLOWED","ALMOST","ALPHA","ALTHOUGH","ALWAYS","AMBER","AMERICA","AMERICAN",
    "AMMUNITION","APPROACHES","APPROACHING","APPROXIMATELY","ARABIAN","ARCHEOLOGICAL",
    "ARCHIPELAGO","ARCTIC","ARKHANGELSK","AROUND","ARRIVAL","ARRIVE","ARRIVING",
    "AUSTRALIA","AUSTRALIAN","AVAILABLE","AVERAGE","AVERAGED","AVERAGES","AVOID",
    "AWARENESS","BAFFIN","BAHAMAS","BALKANS","BANDA","BANKS","BARGES","BASIN",
    "BEACH","BEACONS","BEFORE","BEGINNING","BEHALF","BEHIND","BELCHER","BELGIAN",
    "BELLE","BELOW","BELTS","BENGAL","BERGEN","BERING","BOTTLE","BOTTOM","BOULOGNE",
    "BOUND","BRIDGE","BROKEN","CABLES","CANCEL","CANCELLED","CAUSING","CLARITY",
    "CLEARS","CLYDE","COAST","COASTGUARD","CONSTRUCTION","CONTINUE","COORDINATES",
    "CORAL","CORNER","CORUNA","COURSE","CREWS","CRIMEA","CROSSING",

    # ── Corpus-derived: weather / sea state ───────────────────────────────────
    "WEATHER","MARINE","SYNOPTIC","SITUATION","WINDFORCE","AIRPRESSURE",
    "HEKTOPASCAL","WAVEHEIGHT","TEMPERATURE","STARKWIND","SCHWACHWINDIG",
    "WETTER","WETTERLAGE","WARNNACHRICHT","WARNNACHRICHTEN","ORKANWARNUNG",
    "ORKANWARNUNGEN","STURMTIEF","RANDTIEF","PARTLY","LATER","TIMES",
    "MOVING","TOWARDS","WITHIN","OPERATIONS","SHIPPING","NAVIGATIONAL",
    "DEEPENS","WEAKENS","EXPANDS","FORMING","ISOLATED","PATCHES","POSSIBLE",
    "REACH","SPEED","RANGE","EDGE","DEEP","DRIFT","BUILD","SHIFT","SHIFTS",
    "SWING","SWINGS","SWINGING","RETREAT","REMOVED","SPAR","BUOY","GULF",
    "SOUND","BIGHT","CAPE","ISLE","ISLES","PORT","PORTS","FIELD","LINE",
    "LEVEL","LAKE","CANAL","BANK","LEAD","SERIES","SCHEDULE","REPORT",
    "REPORTS","SYSTEMS","SYSTEM","SERVICES","SERVICE","LANGUAGE","EMAIL",
    "PHONE","TELEPHONE","CONTACT","MINIMUM","REQUIRED","RESTRICTIONS",
    "ESTABLISHED","ASSOCIATED","DIRECTION","DIRECTIONS","DIFFERENT",
    "DIFFICULT","DIRECTLY","INVOLVING","DEPENDING","INSTRUMENT","MEASURING",
    "CONSOLIDATED","DOWNLOAD","INTERNET","PROGRESS","SIGNIFICANT",

    # ── Corpus-derived: German operational vocabulary ─────────────────────────
    "FUER","SICH","WIRD","ODER","NACH","AUCH","TEILS",
    "SEEWETTERDIENST","SEEWETTERDIENSTES","HERAUSGEGEBEN","AMTLICHE",
    "AUFHEBUNG","EINGEZOGEN","ERFORDERLICH","EINGESCHRAENKT","SCHLECHTE",
    "ZEITWEILIG","ZEITWEISE","STRICHWEISE","GEBIETSWEISE","SUEDLICHE",
    "SUEDLICH","SUEDWEST","NORDOST","NORDWESTLICH","WESTLICHE","WESTLICH",
    "WIKINGER","FEHMARN","QUARK","OSTSEEKUESTE","NORDSEEKUESTE",
    "OSTFRIESISCHE","MECKLENBURGER","BODDENGEWAESSER","BODDEN","ODERBANK",
    "HALTENBANK","SUND","SYDOSTBROTTEN","STRALSUND","SZCZECIN","ADRIA",
    "BISKAYA","GOLFE","CANARIAS","IBIZA","MALLORCA","PALMA","PALOS",
    "PYRENEES","AZOREN","FLACHES","KEIL","TIEF","HOCH","WETTER",

    # ── Corpus-derived: Baltic/Nordic ports (ice reports) ─────────────────────
    "FINLAND","OULU","RAAHE","KEMI","VAASA","KOKKOLA","PIETARSAARI",
    "KALAJOKI","PORI","RAUMA","UUSIKAUPUNKI","NAANTALI","TURKU","HANKO",
    "INKOO","KANTVIK","KOVERHAR","LAPPOHJA","TAALINTEHDAS","LOVIISA",
    "KOTKA","HAMINA","MUSSALO","ORRENGRUND","MAARIANHAMINA","SAIMAA",
    "RIGA","NORWAY","PORTUGAL","ROMANIA","BELARUS","UKRAINE","CAUCASUS",
    "CASPIAN","KAZAKHSTAN","ICELAND","IRELAND","CELTIC","PENTLAND",
    "SHETLANDS","FIRTH","SVINOY","LIPARI","BERNHARD",

    # ── Corpus-derived: vessels / equipment / offshore operations ─────────────
    "LIGHTBUOY","LEUCHTTONNE","SPIERENTONNE","SPIERENTONNEN","FEUERSCHIFF",
    "WINDFARM","WINDPARK","DRILLINGS","BOHRUNGEN","MUNITIONSFUND","TAUCHERN",
    "DRONES","DROHNEN","DIVERS","UNDERWATER","ICEBREAKERS","RIDGED","RAFTED",
    "GEOTECHNISCHE","GEOTECHNISCH","MESSGERAET","MESSGERAETE",
    "POLARIS","CALYPSO","SILVRETTA","ZEPHYR","ZENITH","ORCA","EAGLE",
    "SISU","URHO","OTSO","KONTIO","NORDICA","VOIMA","FENNICA","NORDVALEN",
    "KOMMANDOR","FUGRO","GEOQUIP","MANOEVRIERFAEHIG","MANOEVRABILITY",
    "MANOEUVRABILITY","VIKINGER",
}

# ══════════════════════════════════════════════════════════════════════════════
# UMLAUT RESTORATION MAP
# German umlauts are often transmitted as '?' on RTTY; these patterns restore them.
# ══════════════════════════════════════════════════════════════════════════════

_UMLAUT_MAP: list[tuple[str, str]] = [
    (r'S\?DOSTEUROPAS\b', 'SÜDOSTEUROPAS'), (r'S\?DOSTEUROPA\b',  'SÜDOSTEUROPA'),
    (r'S\?DOSTEN\b',      'SÜDOSTEN'),      (r'S\?DOSTL(ICH\w*)', 'SÜDÖSTL\\1'),
    (r'S\?DOST\b',        'SÜDOST'),        (r'S\?DL(ICH\w*)',    'SÜDL\\1'),
    (r'S\?DWEST(\w*)',    'SÜDWEST\\1'),    (r'S\?DOST(\w*)',     'SÜDOST\\1'),
    (r'S\?D\b',           'SÜD'),           (r'N\?RDL(ICH\w*)',   'NÖRDL\\1'),
    (r'WESTL\?CH(\w*)',   'WESTLICH\\1'),   (r'OSTL\?CH(\w*)',    'ÖSTLICH\\1'),
    (r'\?BERGANG(\w*)',   'ÜBERGANG\\1'),   (r'\?BERWIEGEND(\w*)','ÜBERWIEGEND\\1'),
    (r'\?BERQUEREN(\w*)', 'ÜBERQUEREN\\1'), (r'\?BER\b',          'ÜBER'),
    (r'\?NDERT(\w*)',     'ÄNDERT\\1'),     (r'\?NDERUNG(\w*)',   'ÄNDERUNG\\1'),
    (r'\?HNLICH(\w*)',    'ÄHNLICH\\1'),    (r'ST\?RUNG(\w*)',    'STÖRUNG\\1'),
    (r'ST\?RMISCH(\w*)',  'STÜRMISCH\\1'),  (r'ST\?RM\b',         'STURM'),
    (r'B\?EN\b',          'BÖEN'),          (r'B\?IGKEIT(\w*)',   'BÖIGKEIT\\1'),
    (r'M\?SSIG(\w*)',     'MÄSSIG\\1'),     (r'N\?CHST(\w*)',     'NÄCHST\\1'),
    (r'R\?CKSEITE(\w*)',  'RÜCKSEITE\\1'),  (r'ZUR\?CK(\w*)',     'ZURÜCK\\1'),
    (r'R\?CK(\w*)',       'RÜCK\\1'),       (r'\bF\?R\b',         'FÜR'),
    (r'GR\?NLAND(\w*)',   'GRÖNLAND\\1'),   (r'WELLENH\?HE(\w*)', 'WELLENHÖHE\\1'),
    (r'H\?HE(\w*)',       'HÖHE\\1'),       (r'D\?NUNG(\w*)',     'DÜNUNG\\1'),
    (r'BEW\?LKT(\w*)',    'BEWÖLKT\\1'),    (r'GEW\?SSER(\w*)',   'GEWÄSSER\\1'),
    (r'K\?STEN(\w*)',     'KÜSTEN\\1'),     (r'K\?STE\b',         'KÜSTE'),
    (r'KR\?FTIG(\w*)',    'KRÄFTIG\\1'),    (r'M\?GLICH(\w*)',    'MÖGLICH\\1'),
    (r'TR\?BE(\w*)',      'TRÜBE\\1'),      (r'FR\?H(\w*)',       'FRÜH\\1'),
    (r'AUFL\?S(\w*)',     'AUFLÖS\\1'),     (r'VERST\?RK(\w*)',   'VERSTÄRK\\1'),
    (r'ABK\?HL(\w*)',     'ABKÜHL\\1'),     (r'ERW\?RM(\w*)',     'ERWÄRM\\1'),
    (r'ERH\?HT(\w*)',     'ERHÖHT\\1'),


    # ── Corpus-derived umlaut additions ──────────────────────────────────────
    (r'NORD\?STLICH(\w*)',  r'NORDÖSTLICH\g<1>'), (r'\?STLICH(\w*)',      r'ÖSTLICH\g<1>'),
    (r'S\?DNORWEGEN\b',    'SÜDNORWEGEN'),        (r'S\?DLISTSEE\b',     'SÜDOSTSEE'),
    (r'SP\?TER(\w*)',       r'SPÄTER\g<1>'),       (r'VOR\?BERGEHEND(\w*)',r'VORÜBERGEHEND\g<1>'),
    (r'F\?LLT(\w*)',        r'FÄLLT\g<1>'),        (r'SCHW\?CHT(\w*)',    r'SCHWÄCHT\g<1>'),
    (r'R\?GEN\b',           'RÜGEN'),              (r'ELBM\?NDUNG\b',     'ELBMÜNDUNG'),
    (r'BODDENGEW\?SSER\b',  'BODDENGEWÄSSER'),     (r'SK\?LDVIK\b',       'SKÄLDVIK'),
    (r'NORRSK\?R\b',        'NORRSKAR'),           (r'VIDSK\?R\b',        'VIDSKÄR'),
    (r'F\?RBY\b',           'FÄRBY'),              (r'L\?NGN\b',          'LÄNGN'),
]
# ══════════════════════════════════════════════════════════════════════════════
# RUNTIME LEXICON — enriched at startup and on demand
# ══════════════════════════════════════════════════════════════════════════════

_runtime_lexicon: set[str] = set(_MARITIME_BASE)
_corpus_words:    set[str] = set()


def enrich_lexicon_from_db(conn) -> None:
    """
    Mine stored messages for recurring uppercase words (len 4–18, ≥3 occurrences,
    must contain at least one vowel) and add them to _runtime_lexicon.
    Call once at startup and optionally via POST /api/enrich_lexicon.
    """
    global _runtime_lexicon, _corpus_words
    try:
        freq: collections.Counter = collections.Counter()
        for (content,) in conn.execute("SELECT content FROM messages"):
            for word in re.findall(r'\b[A-Z]{4,18}\b', content.upper()):
                if not re.search(r'[AEIOU]', word):
                    continue                          # no vowels → garbled/numeric token
                if word in ('ZCZC', 'NNNN', 'RYRY', 'CCCC'):
                    continue
                freq[word] += 1
        new_words      = {w for w, cnt in freq.items() if cnt >= 3}
        _corpus_words  = new_words - _MARITIME_BASE
        _runtime_lexicon = _MARITIME_BASE | new_words
        print(f"[lexicon] {len(_MARITIME_BASE)} base + {len(_corpus_words)} corpus "
              f"= {len(_runtime_lexicon)} total")
    except Exception as exc:
        print(f"[lexicon] enrichment failed: {exc}")


# ══════════════════════════════════════════════════════════════════════════════
# AUTOCORRECT
# ══════════════════════════════════════════════════════════════════════════════

_CORRUPT_CHARS = frozenset('~\x00\xff')


def apply_umlaut_fix(text: str) -> str:
    for pattern, replacement in _UMLAUT_MAP:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


def _is_corrupt(word: str) -> bool:
    return any(c in _CORRUPT_CHARS for c in word)


def _corrupt_ratio(word: str) -> float:
    return sum(1 for c in word if c in _CORRUPT_CHARS) / len(word)


def _best_match(corrupted: str) -> str | None:
    n = len(corrupted)
    if n < 5 or n > 16:
        return None
    if _corrupt_ratio(corrupted) > 0.5:
        return None
    scored = []
    for cand in _runtime_lexicon:
        if len(cand) != n:
            continue
        score = sum(
            1 if cc == wc else (-2 if cc not in _CORRUPT_CHARS else 0)
            for cc, wc in zip(corrupted.upper(), cand)
        )
        scored.append((score, cand))
    if not scored:
        return None
    best = max(scored, key=lambda x: x[0])[0]
    if best <= 0:
        return None
    top = [c for s, c in scored if s == best]
    if len(top) == 1:
        return top[0]
    if len(top) <= 4:
        return '|'.join(top)
    return None


def autocorrect_message(text: str) -> str:
    text = apply_umlaut_fix(text)
    result = []
    for token in re.split(r'(\s+)', text):
        if not token or token.isspace():
            result.append(token)
            continue
        m = re.match(r'^([^A-Za-z~]*)([A-Za-z~]+)([^A-Za-z~]*)$', token)
        if m and _is_corrupt(m.group(2)):
            fix = _best_match(m.group(2))
            result.append(
                m.group(1) + ('[' + fix + ']' if fix else m.group(2)) + m.group(3)
            )
        else:
            result.append(token)
    return ''.join(result)