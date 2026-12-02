from __future__ import annotations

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