"""Remove stored result rows that the current import rules no longer accept.

Two kinds of rows, both documented in ``docs/SPLIT_MUNICIPALITY_AUDIT.md``:

* rows from candidate and preference files (``CandidDiLista`` and similar),
  which repeat each list's total on every candidate row
  (``app.archive.is_preference_file``);
* documented repeated copies of a row (``app.source_corrections``), such as the
  Senate 1983 PSDI rows of three Abruzzo colleges.

A fresh import already leaves both out; this brings a stored database in line
without downloading the archives again. Only the normalised ``election_results``
and ``party_results`` rows are removed; the raw ``archive_rows`` are kept.
Without ``--write`` the database is opened read-only and the script only
reports what it would remove.

Usage::

    python scripts/apply_source_corrections.py           # report
    python scripts/apply_source_corrections.py --write   # remove the rows
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.archive import is_preference_file  # noqa: E402
from app.config import Settings  # noqa: E402
from app.data_portability import working_database_path  # noqa: E402
from app.source_corrections import REPEATED_ROWS, repeated_row_key  # noqa: E402

TABLES = ("election_results", "party_results")


def preference_rows(connection: sqlite3.Connection) -> dict[str, list[tuple[str, str, str]]]:
    """(category, date, source file) of stored preference files, per table."""
    found: dict[str, list[tuple[str, str, str]]] = {}
    for table in TABLES:
        columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        category = "category" if "category" in columns else "NULL"
        files = connection.execute(
            f"SELECT DISTINCT {category}, election_date, source_file FROM {table}"
        ).fetchall()
        found[table] = [row for row in files if row[2] and is_preference_file(row[2])]
    return found


def repeated_row_ids(connection: sqlite3.Connection) -> list[int]:
    """Ids of election_results rows that repeat an earlier row a correction names."""
    ids: list[int] = []
    for correction in REPEATED_ROWS:
        seen: set[tuple] = set()
        rows = connection.execute(
            """SELECT id, category, region, college, municipality_key, round,
                      result_type, subject, votes
                 FROM election_results
                WHERE category=? AND election_date=?
                ORDER BY catalogue_id, source_file, source_row""",
            (correction.category, correction.election_date.isoformat()),
        ).fetchall()
        for row_id, category, region, college, key, round_number, result_type, subject, votes in rows:
            identity = repeated_row_key(
                category=category,
                election_date=correction.election_date,
                region=region,
                college=college,
                municipality_key=key,
                round_number=round_number,
                result_type=result_type,
                subject=subject,
                votes=votes,
            )
            if identity is None:
                continue
            if identity in seen:
                ids.append(row_id)
            seen.add(identity)
    return ids


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--database", type=Path)
    parser.add_argument("--write", action="store_true", help="remove the rows (default: report only)")
    args = parser.parse_args()
    path = working_database_path(args.database, Settings.from_environment().database_path)
    if not path.exists():
        raise SystemExit(f"No database at {path}; pass --database with the working copy.")
    uri = f"file:{path}" if args.write else f"file:{path}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=60)
    print(f"database: {path} ({'writing' if args.write else 'read-only, report only'})")
    try:
        removed = Counter()
        for table, files in preference_rows(connection).items():
            for category, election_date, source_file in files:
                count = connection.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE election_date=? AND source_file=?",
                    (election_date, source_file),
                ).fetchone()[0]
                print(f"{table}: {category or '':9} {election_date} {source_file}: {count} preference-file rows")
                removed[table] += count
                if args.write:
                    connection.execute(
                        f"DELETE FROM {table} WHERE election_date=? AND source_file=?",
                        (election_date, source_file),
                    )
        ids = repeated_row_ids(connection)
        names = ", ".join(f"{c.category} {c.election_date} {c.region} {c.subject}" for c in REPEATED_ROWS)
        print(f"election_results: {len(ids)} documented repeated rows ({names})")
        removed["election_results"] += len(ids)
        if args.write and ids:
            connection.executemany("DELETE FROM election_results WHERE id=?", ((i,) for i in ids))
        if args.write:
            connection.commit()
        print(f"total: {dict(removed)} ({'removed' if args.write else 'nothing removed; add --write'})")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
