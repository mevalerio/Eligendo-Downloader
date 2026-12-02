"""College composition tables for the district-map versions.

Each table lists, for one district-map version, the municipalities and city
zones that make up every college. It answers how many college pieces a
municipality should have, which the official-page verification compares with
the pieces found on the website and in Open Data.

Tables live in ``district_maps/``. A version shared by both chambers (the 2017
and 2020 maps) has one file per chamber, ``<version>--camera.csv`` and
``<version>--senato.csv``; otherwise the file is ``<version>.csv``.
"""
from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .electoral_laws import DistrictMapVersion, district_map_for
from .utils import slug

REGISTRY_DIR = Path(__file__).with_name("district_maps")
REGISTRY_FIELDS = (
    "map_version",
    "geography",
    "college",
    "municipality",
    "entry_type",
    "entry_text",
    "source_page",
    "ocr_text",
    "match_score",
    "province",
    "correction",
)


@lru_cache(maxsize=None)
def registry_rows(table: str) -> tuple[dict[str, str], ...]:
    path = REGISTRY_DIR / f"{table}.csv"
    if not path.exists():
        return ()
    with path.open(encoding="utf-8", newline="") as handle:
        return tuple(csv.DictReader(handle))


def registry_table(category: str, year: int) -> tuple[DistrictMapVersion, str] | None:
    """The applicable map version and the name of its table, if one exists."""
    version = district_map_for(category, year)
    if version is None:
        return None
    for table in (f"{version.id}--{category}", version.id):
        if registry_rows(table):
            return version, table
    return None


# Constituency labels that changed between elections under the same map.
GEOGRAPHY_ALIASES = {"abruzzi": "abruzzo"}


def _key(value: str | None) -> str:
    """Compare bilingual names ("ALDINO/ALDEIN", "TRENTINO-ALTO ADIGE/SUDTIROL") by the Italian part."""
    key = slug((value or "").split("/")[0])
    return GEOGRAPHY_ALIASES.get(key, key)


def _registry_index(table: str) -> dict[tuple[str, str], set[int]]:
    """(geography key, municipality key) -> colleges, built once per loaded table."""
    rows = registry_rows(table)
    cached = _INDEX.get(table)
    if cached is not None and cached[0] is rows:
        return cached[1]
    index: dict[tuple[str, str], set[int]] = {}
    for row in rows:
        if row["municipality"]:
            key = (_key(row["geography"]), _key(row["municipality"]))
            index.setdefault(key, set()).add(int(row["college"]))
    _INDEX[table] = (rows, index)
    return index


_INDEX: dict[str, tuple[tuple[dict[str, str], ...], dict[tuple[str, str], set[int]]]] = {}


def legal_colleges(
    *,
    category: str,
    year: int,
    municipality: str,
    geography: str | None,
) -> dict[str, Any] | None:
    """Return the colleges the law assigns to a municipality.

    ``geography`` is the constituency for the Chamber and the region for the
    Senate. ``None`` is returned when no table covers the election, so callers
    can report the check as not available.
    """
    found = registry_table(category, year)
    if found is None:
        return None
    version, table = found
    municipality_key = _key(municipality)
    geography_key = _key(geography)
    colleges = sorted(
        {
            college
            for (row_geography, row_municipality), numbers in _registry_index(table).items()
            if row_municipality == municipality_key
            and (not geography_key or row_geography == geography_key)
            for college in numbers
        }
    )
    return {
        "mappa_collegi_versione": version.id,
        "collegi": colleges,
        "fonti_ids": list(version.source_ids),
    }


ROSATELLUM_COLLEGE = re.compile(r"(?:\bU|^)0*(\d{1,3})\b")


def page_college_number(
    category: str, year: int, college_label: str | None, query_codes: dict[str, str]
) -> int | None:
    """Single-member college number of a website page, in the registry's numbering.

    1994-2001 pages carry it as the ``lev2`` code. 2018 and 2022 pages name the
    college ("PIEMONTE 1 - U01 (TORINO: ...)", "01 TORINO - ZONA STATISTICA 16");
    the number restarts in each constituency or region, as in the registry.
    """
    version = district_map_for(category, year)
    if version is None or "collegio" not in version.geography_level:
        return None  # constituency- or region-level maps have no single-member colleges
    if version.id.startswith("parliament-rosatellum"):
        found = ROSATELLUM_COLLEGE.search(college_label or "")
        if found:
            return int(found.group(1))
        value = str(query_codes.get("lev3", ""))
        return int(value) if value.isdigit() else None
    value = str(query_codes.get("lev2", ""))
    return int(value) if value.isdigit() else None
