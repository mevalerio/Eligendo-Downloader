"""Export municipality-level results, taking the Ministry website as ground truth.

For every municipality of the Chamber, Senate, European, regional and
municipal elections:

* where the historical-results website (elezionistorico.interno.gov.it) has
  been read and verified, the figures are the website's, with split
  municipalities recombined from their college pieces;
* elsewhere the Open Data figures are used, chosen and recombined by the same
  rules the verification uses.

Every row says which source it comes from (``fonte``) and how the two sources
compare (``stato_verifica``, ``stato_confronto``), so the Open Data errors stay
visible without leaking into the figures.

Files written to ``--out`` (default ``outputs/municipality-results``), one pair
per election category, gzip-compressed CSV in UTF-8::

    municipalities_<category>.csv.gz   one row per municipality and election
    votes_<category>.csv.gz             one row per municipality, election, round and list or candidate
    manifest.json                       row counts by source and verification status

The database is opened read-only.

Usage::

    python scripts/export_municipality_dataset.py
    python scripts/export_municipality_dataset.py --category camera --out D:/exports
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
import time
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from datetime import date, datetime, timezone
from itertools import groupby
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.data_portability import working_database_path  # noqa: E402
from app.database import ReadOnlyDatabase, geography_matches, geography_municipality_key  # noqa: E402
from app.label_corrections import corrected_municipality  # noqa: E402
from app.utils import slug  # noqa: E402

CATEGORIES = ("camera", "senato", "europee", "regionali", "comunali")
PLACE_FIELDS = [
    "tipo_elezione", "data", "regione", "provincia", "circoscrizione", "comune", "chiave", "unita", "fonte",
]
MUNICIPALITY_FIELDS = PLACE_FIELDS + [
    "pagine_ufficiali", "aventi_diritto", "votanti", "voti_validi", "voti_validi_base",
    "stato_verifica", "completezza", "motivi_completezza", "file_open_data",
]
VOTE_FIELDS = PLACE_FIELDS + [
    "turno", "tipo_risultato", "soggetto", "voti", "quota", "seggi", "voti_open_data", "stato_confronto",
]


def italian_key(name: str) -> str:
    """Key of a municipality name by its Italian part ("LUSON/LÜSEN" -> "luson")."""
    return slug(name.split("/")[0])


def same_place_name(open_data: dict, website: dict) -> bool:
    """Whether an Open Data label plausibly names a website municipality.

    The same Italian name ("LUSON/L_SEN" for "LUSON/LÜSEN"), or a near spelling
    ("CAMOSAMIERO" for "CAMPOSAMPIERO") in the same province or region.
    """
    first, second = italian_key(open_data["comune"]), italian_key(website["comune"])
    if first == second:
        return True
    same_area = geography_matches(
        {"province": open_data["provincia"], "region": open_data["regione"],
         "constituency": open_data["circoscrizione"]},
        province=website["provincia"], region=website["regione"], constituency=website["circoscrizione"],
    )
    return same_area and SequenceMatcher(None, first, second).ratio() >= 0.8


def share(votes: int | None, total: int) -> float | None:
    return round(votes / total, 6) if votes is not None and total else None


def website_rows(connection, category: str, covered: dict, unmatched: dict) -> tuple[list[dict], list[dict]]:
    """Municipality and vote rows for every verified municipality of a category."""
    places: dict[int, dict] = {}
    comparisons: dict[int, dict[str, dict]] = {}
    municipalities = []
    for row in connection.execute(
        """SELECT id, election_date, municipality, municipality_key, status, official_pages,
                  official_electors, official_voters, official_valid_votes, completeness, payload_json
             FROM official_municipality_verifications
            WHERE category=? AND municipality_key LIKE '_:%'""",
        (category,),
    ):
        payload = json.loads(row["payload_json"])
        place = {
            "tipo_elezione": category,
            "data": row["election_date"],
            "regione": payload.get("regione"),
            "provincia": payload.get("provincia"),
            "circoscrizione": payload.get("circoscrizione"),
            "comune": row["municipality"],
            "chiave": row["municipality_key"],
            "unita": "comune",
            "fonte": "website",
        }
        places[row["id"]] = place
        comparisons[row["id"]] = {
            party["partito_ufficiale"]: party
            for party in payload.get("partiti") or []
            if party.get("partito_ufficiale")
        }
        covered[(category, row["election_date"], slug(row["municipality"]))].append(
            (place["provincia"], place["regione"], place["circoscrizione"])
        )
        if row["status"] == "local_data_missing":
            unmatched[(category, row["election_date"])].append(place)
        municipalities.append({
            **place,
            "pagine_ufficiali": row["official_pages"],
            "aventi_diritto": row["official_electors"],
            "votanti": row["official_voters"],
            "voti_validi": row["official_valid_votes"],
            "voti_validi_base": payload.get("voti_validi_base") or "page_total",
            "stato_verifica": row["status"],
            "completezza": row["completeness"] or payload.get("completezza"),
            "motivi_completezza": ";".join(payload.get("completezza_motivi") or []),
            "file_open_data": None,
        })

    votes = []
    results = connection.execute(
        """SELECT r.verification_id, r.result_type, r.subject, r.round, r.votes, r.seats
             FROM official_municipality_results r
             JOIN official_municipality_verifications v ON v.id = r.verification_id
            WHERE v.category=? AND v.municipality_key LIKE '_:%'
            ORDER BY r.verification_id, r.result_type, r.round, r.subject""",
        (category,),
    )
    for verification_id, rows in groupby(results, key=lambda row: row["verification_id"]):
        rows = list(rows)
        place = places[verification_id]
        compared = comparisons[verification_id]
        has_lists = any(row["result_type"] == "list" for row in rows)
        totals = Counter()
        for row in rows:
            totals[(row["result_type"], row["round"])] += row["votes"] or 0
        for row in rows:
            # The verification compares lists where a page has them, candidates otherwise.
            comparison = compared.get(row["subject"]) if (row["result_type"] == "list") == has_lists else None
            votes.append({
                **place,
                "turno": None if row["round"] == -1 else row["round"],
                "tipo_risultato": row["result_type"],
                "soggetto": row["subject"],
                "voti": row["votes"],
                "quota": share(row["votes"], totals[(row["result_type"], row["round"])]),
                "seggi": row["seats"],
                "voti_open_data": comparison.get("voti_ricostruiti") if comparison else None,
                "stato_confronto": comparison.get("stato") if comparison else "not_compared",
            })
    return municipalities, votes


def open_data_rows(
    database, connection, category: str, covered: dict, unmatched: dict, skipped: list
) -> tuple[list[dict], list[dict]]:
    """Municipality and vote rows from Open Data where the website was not verified.

    A row is skipped (and listed in ``skipped``) when the website has a
    municipality of the same name in that election whose Open Data was not
    found: the Open Data row is then most likely that municipality under a
    misspelt label, and adding it would count it twice.
    """
    groups: dict[tuple, dict] = {}
    for row in connection.execute(
        """SELECT DISTINCT election_date, municipality, region, province, constituency, college
             FROM election_results
            WHERE category=? AND municipality IS NOT NULL""",
        (category,),
    ):
        canonical = corrected_municipality(
            row["municipality"],
            category=category,
            year=int(row["election_date"][:4]),
            geography=row["constituency"] or row["region"],
            college_label=row["college"],
        )
        if not canonical:
            continue
        unit = {"province": row["province"], "region": row["region"], "constituency": row["constituency"]}
        verified = covered.get((category, row["election_date"], slug(canonical)), [])
        if any(geography_matches(unit, province=p, region=r, constituency=c) for p, r, c in verified):
            continue
        key = (row["election_date"], slug(canonical), row["province"], row["region"], row["constituency"])
        groups.setdefault(key, {"municipality": canonical, "election_date": row["election_date"], **unit})

    municipalities, votes = [], []
    seen = set()
    for group in groups.values():
        election_date = date.fromisoformat(group["election_date"])
        layer = database.municipality_election_layer(
            municipality=group["municipality"], category=category, election_date=election_date,
            province=group["province"], region=group["region"], constituency=group["constituency"],
        )
        if layer is None:
            continue
        place = {
            "tipo_elezione": category,
            "data": group["election_date"],
            "regione": group["region"],
            "provincia": group["province"],
            "circoscrizione": group["constituency"],
            "comune": group["municipality"],
            "chiave": geography_municipality_key(
                group["municipality"], group["province"], group["region"], group["constituency"]
            ),
            "unita": "fuori_sede" if slug(group["region"] or "") == "fuori_sede" else "comune",
            "fonte": "open_data",
        }
        if (place["data"], place["chiave"]) in seen:
            continue
        seen.add((place["data"], place["chiave"]))
        twins = [
            twin["comune"] for twin in unmatched.get((category, place["data"]), [])
            if same_place_name(place, twin)
        ]
        if twins:
            skipped.append({"data": place["data"], "open_data": place["comune"], "website": twins})
            continue
        municipalities.append({
            **place,
            "pagine_ufficiali": None,
            "aventi_diritto": layer["aventi_diritto"],
            "votanti": layer["votanti"],
            "voti_validi": layer["voti_risultato"],
            "voti_validi_base": f"sum_of_{layer['tipo_risultato']}",
            "stato_verifica": "not_verified",
            "completezza": None,
            "motivi_completezza": None,
            "file_open_data": layer["fonte_file"],
        })
        parties = database.municipality_party_totals(
            municipality=group["municipality"], category=category, election_date=election_date,
            source_file=layer["fonte_file"], result_type=layer["tipo_risultato"], round_number=layer["turno"],
            province=group["province"], region=group["region"], constituency=group["constituency"],
        )
        total = sum(int(party["votes"] or 0) for party in parties)
        for party in parties:
            votes.append({
                **place,
                "turno": layer["turno"],
                "tipo_risultato": layer["tipo_risultato"],
                "soggetto": party["subject"],
                "voti": party["votes"],
                "quota": share(party["votes"], total),
                "seggi": None,
                "voti_open_data": party["votes"],
                "stato_confronto": "not_verified",
            })
    return municipalities, votes


def write(path: Path, fields: list[str], rows: list[dict]) -> None:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda row: (row["data"], row["chiave"], *(
            str(row.get(name) or "") for name in ("tipo_risultato", "turno", "soggetto")))))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database", type=Path)
    parser.add_argument("--category", choices=CATEGORIES, action="append",
                        help="limit to one category (repeatable); default all five")
    parser.add_argument("--out", type=Path, default=ROOT / "outputs" / "municipality-results")
    args = parser.parse_args()
    path = working_database_path(args.database, Settings.from_environment().database_path)
    if not path.exists():
        raise SystemExit(f"No database at {path}; pass --database with the working copy.")
    database = ReadOnlyDatabase(path)
    args.out.mkdir(parents=True, exist_ok=True)
    print(f"database: {path} (read-only)\noutput:   {args.out}")
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "database": str(path),
        "ground_truth": "elezionistorico.interno.gov.it",
        "categories": {},
    }
    for category in args.category or CATEGORIES:
        started = time.monotonic()
        covered: dict[tuple, list] = defaultdict(list)
        unmatched: dict[tuple, list] = defaultdict(list)
        skipped: list[dict] = []
        with database.connect() as connection:
            municipalities, votes = website_rows(connection, category, covered, unmatched)
            extra_municipalities, extra_votes = open_data_rows(
                database, connection, category, covered, unmatched, skipped
            )
        municipalities += extra_municipalities
        votes += extra_votes
        write(args.out / f"municipalities_{category}.csv.gz", MUNICIPALITY_FIELDS, municipalities)
        write(args.out / f"votes_{category}.csv.gz", VOTE_FIELDS, votes)
        summary = {
            "elections": len({row["data"] for row in municipalities}),
            "municipality_rows": len(municipalities),
            "vote_rows": len(votes),
            "by_source": dict(Counter(row["fonte"] for row in municipalities)),
            "by_status": dict(Counter(row["stato_verifica"] for row in municipalities)),
            "by_unit": dict(Counter(row["unita"] for row in municipalities)),
            "open_data_rows_skipped_as_possible_duplicates": skipped,
        }
        manifest["categories"][category] = summary
        print(f"{category:9} {summary['elections']:3} elections, {summary['municipality_rows']:7} municipalities "
              f"{summary['by_source']}, {summary['vote_rows']:8} vote rows"
              f"{f', {len(skipped)} possible duplicates skipped' if skipped else ''} ({time.monotonic() - started:.0f}s)")
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
