"""Re-run official-page verification from the website pages already stored.

Applies the current matching, comparison and correction rules to stored
results without contacting the website. Without ``--write`` the database is
opened read-only and the script only reports what would change.

Usage::

    python scripts/reverify_from_snapshots.py --category europee --date 1994-06-12
    python scripts/reverify_from_snapshots.py --category regionali            # every date
    python scripts/reverify_from_snapshots.py --only-flagged                   # all elections, non-exact results only
    python scripts/reverify_from_snapshots.py --only-flagged --write           # store the new results
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.data_portability import working_database_path  # noqa: E402
from app.database import Database, geography_municipality_key  # noqa: E402
from app.label_corrections import page_municipality  # noqa: E402
from app.schemas import PageResult  # noqa: E402
from app.service import EligendoService  # noqa: E402

CATEGORIES = {"C": "camera", "S": "senato", "E": "europee", "R": "regionali", "G": "comunali"}
CODES = {category: code for code, category in CATEGORIES.items()}


class ReadOnlyDatabase(Database):
    """The working database, opened without schema migrations or writes."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection


def elections(database: Database, category: str | None, election_date: date | None) -> list[tuple[str, date]]:
    clauses, parameters = ["municipality IS NOT NULL"], []
    if category:
        clauses.append("election_code=?")
        parameters.append(CODES[category])
    if election_date:
        clauses.append("election_date=?")
        parameters.append(election_date.isoformat())
    with database.connect() as connection:
        rows = connection.execute(
            f"SELECT DISTINCT election_code, election_date FROM page_snapshots WHERE {' AND '.join(clauses)} "
            "ORDER BY election_date, election_code",
            parameters,
        ).fetchall()
    return [(CATEGORIES[code], date.fromisoformat(day)) for code, day in rows if code in CATEGORIES]


def grouped_pages(database: Database, category: str, election_date: date) -> dict[str, list[PageResult]]:
    """Latest snapshot of every municipality page, grouped as the reconcile crawl groups them."""
    with database.connect() as connection:
        rows = connection.execute(
            """SELECT payload_json FROM page_snapshots
                WHERE id IN (SELECT MAX(id) FROM page_snapshots
                              WHERE election_code=? AND election_date=? AND municipality IS NOT NULL
                              GROUP BY source_url)""",
            (CODES[category], election_date.isoformat()),
        ).fetchall()
    groups: dict[str, list[PageResult]] = defaultdict(list)
    for (payload,) in rows:
        page = PageResult.model_validate_json(payload)
        municipality = page_municipality(category, page)
        if municipality:
            key = geography_municipality_key(
                municipality, page.geography.provincia, page.geography.regione, page.geography.circoscrizione
            )
            groups[key].append(page)
    return groups


def stored_state(database: Database, category: str, election_date: date) -> dict[str, tuple[str, str | None]]:
    with database.connect() as connection:
        rows = connection.execute(
            """SELECT municipality_key, status, payload_json FROM official_municipality_verifications
                WHERE category=? AND election_date=?""",
            (category, election_date.isoformat()),
        ).fetchall()
    state = {}
    for key, status, payload in rows:
        legal = (json.loads(payload).get("verifica_conteggio_legale") or {}).get("stato")
        state[key] = (status, legal)
    return state


def remove_legacy_rows(database: Database, category: str, election_date: date) -> int:
    """Delete verification rows keyed without geography (written by an early version).

    Current keys always carry a ``p:``, ``r:`` or ``c:`` prefix, because a page
    without geography is refused; a bare key duplicates a current row.
    """
    with database.connect() as connection:
        ids = [row[0] for row in connection.execute(
            """SELECT id FROM official_municipality_verifications
                WHERE category=? AND election_date=? AND municipality_key NOT LIKE '_:%'""",
            (category, election_date.isoformat()),
        )]
        connection.executemany("DELETE FROM official_municipality_results WHERE verification_id=?", ((i,) for i in ids))
        connection.executemany("DELETE FROM official_municipality_verifications WHERE id=?", ((i,) for i in ids))
    return len(ids)


def closures(database: Database, category: str, election_date: date) -> dict[str, dict]:
    try:
        rows = database.parent_closures(category=category, election_date=election_date)
    except sqlite3.OperationalError:  # table absent in an older database
        return {}
    return {url: row for row in rows for url in row.get("child_urls", [])}


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-verify stored website pages with the current rules.")
    parser.add_argument("--database", type=Path)
    parser.add_argument("--category", choices=sorted(CODES))
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--only-flagged", action="store_true",
                        help="re-verify only municipalities whose stored result is not an exact match")
    parser.add_argument("--write", action="store_true", help="store the new results (default: report only)")
    args = parser.parse_args()
    settings = Settings.from_environment()
    path = working_database_path(args.database, settings.database_path)
    if not path.exists():
        raise SystemExit(f"No database at {path}; pass --database with the working copy.")
    database: Database = Database(path) if args.write else ReadOnlyDatabase(path)
    service = EligendoService(settings, database)
    print(f"database: {path} ({'writing' if args.write else 'read-only, report only'})")
    grand = Counter()
    try:
        selected = elections(database, args.category, args.date)
        if not selected:
            print("No stored website pages match; is this the working database? Pass --database to choose it.")
        for category, election_date in selected:
            started = time.monotonic()
            before = stored_state(database, category, election_date)
            groups = grouped_pages(database, category, election_date)
            if args.only_flagged:
                groups = {
                    key: pages for key, pages in groups.items()
                    if before.get(key, ("missing", None))[0] != "exact_match"
                    or before.get(key, (None, None))[1] == "mismatch"
                }
            if not groups:
                continue
            if args.write:
                database.seed_official_verification_queue(category=category, election_date=election_date)
                legacy = remove_legacy_rows(database, category, election_date)
                if legacy:
                    print(f"   {category} {election_date}: removed {legacy} rows keyed without geography")
            parents = closures(database, category, election_date)
            changes = Counter()
            errors = 0
            for key, pages in groups.items():
                try:
                    result = service.verify_official_page_results(
                        pages, store=args.write, complete_set=True, closures=parents
                    )
                except ValueError as exc:
                    errors += 1
                    print(f"   {category} {election_date} {key}: {exc}")
                    continue
                old = before.get(key, ("not verified", None))[0]
                changes[(old, result["stato"])] += 1
            moved = {f"{old} -> {new}": n for (old, new), n in changes.items() if old != new}
            same = sum(n for (old, new), n in changes.items() if old == new)
            grand.update({"municipalities": sum(changes.values()), "changed": sum(moved.values()), "errors": errors})
            print(f"{category:9} {election_date}: {sum(changes.values()):5} re-verified, {same} unchanged, "
                  f"changes {moved or '{}'}{f', {errors} errors' if errors else ''} ({time.monotonic() - started:.0f}s)")
    finally:
        service.close()
    print(f"total: {dict(grand)}{'' if args.write else ' (nothing written; add --write to store)'}")


if __name__ == "__main__":
    main()
