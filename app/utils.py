from __future__ import annotations

import html
import re
import unicodedata
from datetime import date, datetime


def clean_text(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def slug(value: str) -> str:
    normalised = unicodedata.normalize("NFKD", clean_text(value))
    ascii_value = "".join(char for char in normalised if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", "_", ascii_value.casefold()).strip("_")


HISTORICALLY_SPLIT_MUNICIPALITIES = (
    "REGGIO CALABRIA",
    "BRESCIA",
    "BOLOGNA",
    "CAGLIARI",
    "CATANIA",
    "FERRARA",
    "FIRENZE",
    "FOGGIA",
    "GENOVA",
    "LIVORNO",
    "MESSINA",
    "MILANO",
    "MODENA",
    "NAPOLI",
    "PALERMO",
    "PADOVA",
    "PARMA",
    "PERUGIA",
    "PRATO",
    "RAVENNA",
    "RIMINI",
    "SALERNO",
    "TARANTO",
    "TORINO",
    "TRIESTE",
    "VENEZIA",
    "BARI",
    "ROMA",
    "VERONA",
)
# Official alternative names; Open Data uses both for Reggio Calabria (1994-1996).
MUNICIPALITY_ALIASES = {
    "reggio di calabria": "REGGIO CALABRIA",
    "ionadi": "JONADI",  # Open Data spells the Calabrian municipality both ways
    "camosamiero": "CAMPOSAMPIERO",  # European 1999 Open Data misspelling
    # The 2018 Chamber and Senate Open Data files for Trentino-Alto Adige garble
    # accented letters (Ö as Í, Ü as "_", È as "+"); the website spells them right.
    "fie' allo sciliar/víls am schlern": "FIE' ALLO SCILIAR/VÖLS AM SCHLERN",
    "funes/villníss": "FUNES/VILLNÖSS",
    "luson/l_sen": "LUSON/LÜSEN",
    "meltina/mílten": "MELTINA/MÖLTEN",
    "rio di pusteria/m_hlbach": "RIO DI PUSTERIA/MÜHLBACH",
    "santa cristina valgardena/st. christina in gríden": "SANTA CRISTINA VALGARDENA/ST. CHRISTINA IN GRÖDEN",
    "selva dei molini/m_hlwald": "SELVA DEI MOLINI/MÜHLWALD",
    "selva di val gardena/wolkenstein in gríden": "SELVA DI VAL GARDENA/WOLKENSTEIN IN GRÖDEN",
    "s+n jan di fassa": "SÈN JAN DI FASSA",
    "tubre/taufers im m_nstertal": "TUBRE/TAUFERS IM MÜNSTERTAL",
    "verano/víran": "VERANO/VÖRAN",
}
# Province, region and constituency labels that name the same place.
PLACE_ALIASES = {
    "reggio_nell_emilia": "reggio_emilia",
    "reggio_di_calabria": "reggio_calabria",
    "abruzzi": "abruzzo",
}


def canonical_municipality(value: str | None) -> str | None:
    cleaned = clean_text(value)
    if not cleaned:
        return None
    folded = cleaned.casefold()
    if folded in MUNICIPALITY_ALIASES:
        return MUNICIPALITY_ALIASES[folded]
    explicit_part = re.fullmatch(
        r"parte\s+(?:di|del)\s+comune(?:\s+di)?\s+(.+)",
        folded,
    )
    if explicit_part:
        municipality = clean_text(explicit_part.group(1)).upper()
        if municipality == "REGGIO DI CALABRIA":
            return "REGGIO CALABRIA"
        return municipality
    for municipality in HISTORICALLY_SPLIT_MUNICIPALITIES:
        base = municipality.casefold()
        if (
            folded.startswith(f"{base} - ")
            or folded.startswith(f"{base} centro")
            or folded.startswith(f"{base} nord")
            or folded.startswith(f"{base} sud")
            or folded.startswith(f"{base} est")
            or folded.startswith(f"{base} ovest")
            or folded.startswith(f"{base} zona ")
            or folded.startswith(f"{base}: municipio ")
            or folded.startswith(f"{base}: quartiere ")
            or folded.startswith(f"{base}: zona ")
            or re.fullmatch(rf"{re.escape(base)}\s+\d+", folded)
            or re.fullmatch(rf"{re.escape(base)}\s+[ivxlcdm]+", folded)
        ):
            return municipality
    return cleaned


def parse_italian_int(value: str | None) -> int | None:
    if value is None:
        return None
    cleaned = clean_text(value).replace(".", "").replace(" ", "")
    if not cleaned or not re.fullmatch(r"[-+]?\d+", cleaned):
        return None
    return int(cleaned)


def parse_italian_float(value: str | None) -> float | None:
    if value is None:
        return None
    cleaned = clean_text(value).replace("%", "").replace(" ", "")
    if not cleaned:
        return None
    if "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_date(value: str) -> date:
    value = value.strip()
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    raise ValueError(f"Invalid date: {value!r}")


def place_key(value: str | None) -> str:
    """Normalise a province, region or constituency label for comparison.

    Bilingual labels compare by their Italian part ("TRENTINO-ALTO ADIGE/SUDTIROL"),
    which also absorbs garbled characters in the German part, and known
    alternative names are merged ("REGGIO NELL'EMILIA" and "REGGIO EMILIA").
    """
    key = slug((value or "").split("/")[0])
    return PLACE_ALIASES.get(key, key)


def municipality_key_variants(municipality: str) -> tuple[str, ...]:
    """Stored municipality keys that may hold rows of one canonical municipality."""
    canonical = slug(canonical_municipality(municipality) or municipality)
    names = {canonical} | {
        slug(alias) for alias, target in MUNICIPALITY_ALIASES.items() if slug(target) == canonical
    }
    variants = set(names)
    for name in names:
        variants |= {
            f"parte_di_comune_{name}",
            f"parte_di_comune_di_{name}",
            f"parte_del_comune_di_{name}",
        }
    return tuple(sorted(variants))


def abbreviates(first: str, second: str) -> bool:
    """Whether two list names are one name with some words abbreviated.

    "FED.DEI VERDI" and "FEDERAZIONE DEI VERDI", or "LEGA D'AZIONE MERID." and
    "LEGA D'AZIONE MERIDIONALE": the same number of words, each word of one
    being the start of the corresponding word of the other.
    """
    a = re.findall(r"\w+", first.upper())
    b = re.findall(r"\w+", second.upper())
    if not a or len(a) != len(b) or a == b:
        return False
    return all(x.startswith(y) or y.startswith(x) for x, y in zip(a, b))


def _name_words(value: str) -> list[str]:
    return re.findall(r"\w+", html.unescape(value).upper())


def same_list_name(first: str, second: str) -> bool:
    """Whether two differently written list names are plausibly the same list.

    Beyond :func:`abbreviates`, this accepts the ways the Open Data files shorten
    names the website prints in full:

    * an HTML entity left in the text: "PAS - FLB&LT" and "PAS - FLB<";
    * a name cut at a field limit: "CIRIELLI PRESIDENTE PER LA CAMPANIA - MODERATI E"
      (or "... CIVICA AIELL") for the full name;
    * a shortened name, each of whose words (in order) starts a word of the full
      name: "FED.VERDI-CIVICA" for "FEDERAZIONE DEI VERDI-CIVICA", "IO RESTO IN
      CALABRIA CON CALLIPO" for "... CON PIPPO CALLIPO PRESIDENTE";
    * an acronym: "PCI" for "PARTITO COMUNISTA ITALIANO".

    The shortened name needs at least three words, starting the full name, so
    short generic names ("LISTA A" and "LISTA A B") are not paired. Callers
    must still keep only one-to-one pairings.
    """
    if abbreviates(first, second):
        return True
    a, b = _name_words(first), _name_words(second)
    if not a or not b:
        return False
    if a == b:
        return first != second
    short, long = (a, b) if len(a) < len(b) else (b, a)
    if len(short) == 1:
        word = short[0]
        if len(word) < 2 or not word.isalpha() or len(long) < 2:
            return False
        return word in {"".join(w[0] for w in long), "".join(w[0] for w in long if len(w) > 2)}
    if len(short) < 3 or not long[0].startswith(short[0]):
        return False
    position = 1
    for word in short[1:]:
        while position < len(long) and not long[position].startswith(word):
            position += 1
        if position == len(long):
            return False
        position += 1
    return True