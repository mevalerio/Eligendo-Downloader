"""Build the 2020 college registry (2022 onwards) from the official Open Data lists.

The Ministry publishes the composition of every single-member college as CSV in
its Open Data catalogue (``catalogoagid``)::

    elenco-collegi-comuni-camera.csv   CIRCOSCRIZIONE;COLLEGIO PLURINOMINALE;COLLEGIO UNINOMINALE;COMUNE;SIGLA PROVINCIA
    elenco-collegi-comuni-senato.csv   CIRCOSCRIZIONE REGIONALE;...

These describe the map of Legislative Decree 177/2020 (147 Chamber and 74
Senate single-member colleges). The script writes
``app/district_maps/parliament-rosatellum-2020--<chamber>.csv``; a municipality
listed in several colleges is a split city.

Usage::

    python scripts/import_district_maps_2020.py
    python scripts/import_district_maps_2020.py --source DIR   # use downloaded copies
"""
from __future__ import annotations

import argparse
import csv
import io
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.district_registry import REGISTRY_DIR, REGISTRY_FIELDS  # noqa: E402
from app.utils import canonical_municipality  # noqa: E402

BASE_URL = "https://dait.interno.gov.it/documenti/opendata/catalogoagid/"
MAP_VERSION = "parliament-rosatellum-2020"
SOURCES = {
    "camera": "elenco-collegi-comuni-camera.csv",
    "senato": "elenco-collegi-comuni-senato.csv",
}
COLLEGE_NUMBER = re.compile(r"\bU(\d{1,3})\b")


def read_source(name: str, source: Path | None) -> str:
    if source is not None:
        return (source / name).read_text(encoding="utf-8-sig")
    from app.http_client import SafeHttpClient

    client = SafeHttpClient(timeout=60, interval=1.0)
    try:
        return client.get(BASE_URL + name, max_bytes=50_000_000).content.decode("utf-8-sig")
    finally:
        client.close()


def municipality_name(value: str) -> str:
    """Official bilingual names ("BOLZANO/BOZEN") keep their Italian form."""
    italian = value.split("/")[0].strip()
    return (canonical_municipality(italian) or italian).upper()


def build(chamber: str, text: str) -> list[dict[str, object]]:
    reader = csv.reader(io.StringIO(text), delimiter=";")
    next(reader)  # header
    rows = []
    for geography, _plurinominal, college, municipality, province in reader:
        number = COLLEGE_NUMBER.search(college)
        if number is None:
            raise ValueError(f"No single-member college number in {college!r}")
        rows.append({
            "map_version": MAP_VERSION,
            "geography": geography.strip(),
            "college": int(number.group(1)),
            "municipality": municipality_name(municipality),
            "entry_type": "whole",
            "entry_text": college.strip(),
            "source_page": "",
            "ocr_text": municipality.strip(),
            "match_score": 1.0,
            "province": province.strip(),
        })
    # A municipality that appears in several colleges of a geography is split.
    pieces = Counter((row["geography"], row["province"], row["municipality"]) for row in rows)
    for row in rows:
        if pieces[(row["geography"], row["province"], row["municipality"])] > 1:
            row["entry_type"] = "zone"
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", type=Path, help="directory holding downloaded copies of the CSVs")
    parser.add_argument("--out", type=Path, default=REGISTRY_DIR)
    args = parser.parse_args()
    for chamber, name in SOURCES.items():
        rows = build(chamber, read_source(name, args.source))
        target = args.out / f"{MAP_VERSION}--{chamber}.csv"
        with target.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=REGISTRY_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        colleges = {(row["geography"], row["college"]) for row in rows}
        split = {(row["geography"], row["municipality"]) for row in rows if row["entry_type"] == "zone"}
        print(f"{chamber}: {len(colleges)} colleges, {len(rows)} entries, {len(split)} split municipalities -> {target}")


if __name__ == "__main__":
    main()
