"""Report whether the local dataset is complete. Opens the database read-only.

Four layers are checked:

1. archives   - every archive in the official Open Data catalogue is imported;
2. elections  - every imported election has a finished website reconciliation;
3. municipalities - every municipality of an election has a website verification
   (nothing left pending or failed in the work queue);
4. pieces     - split municipalities have every college piece the law assigns
   (where a college registry covers the election).

Usage::

    python scripts/check_completeness.py
    python scripts/check_completeness.py --offline        # skip the catalogue download
    python scripts/check_completeness.py --csv report.csv  # per-election table
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.data_portability import working_database_path  # noqa: E402


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def check_archives(connection: sqlite3.Connection, settings: Settings) -> list[str]:
    from app.catalogue import CATALOGUE_URL, parse_catalogue_html
    from app.http_client import SafeHttpClient

    client = SafeHttpClient(
        timeout=settings.request_timeout_seconds, interval=settings.request_interval_seconds
    )
    try:
        html = client.get(CATALOGUE_URL).content.decode("utf-8", errors="replace")
    finally:
        client.close()
    # Filenames are compared without case: the catalogue lists "Europee-20240609.zip"
    # for the archive published as "europee-20240609.zip".
    official = {
        (entry.category, entry.election_date.isoformat() if entry.election_date else "", entry.filename.lower())
        for entry in parse_catalogue_html(html)
    }
    local = {
        (row["category"], row["election_date"], row["filename"].lower())
        for row in connection.execute("SELECT category, election_date, filename FROM catalogues")
    }
    imported_elections = {
        (row["category"], row["election_date"])
        for row in connection.execute("SELECT DISTINCT category, election_date FROM catalogues")
    }
    missing = sorted(official - local)
    # The "catalogoagid" section republishes some elections as CSV and adds reference
    # tables (college lists, polling stations, census); it holds no further elections.
    elections = [item for item in missing if item[0] != "catalogoagid"]
    secondary = [item for item in missing if item[0] == "catalogoagid"]
    print(f"\n1. ARCHIVES: {len(official)} in the official catalogue, {len(local)} imported; "
          f"{len(elections)} election archives missing, {len(secondary)} CSV copies or reference tables not imported")
    for category, election_date, filename in elections:
        print(f"   MISSING election archive: {category:12} {election_date or '(no date)':10} {filename}")
    for category, election_date, filename in secondary:
        note = ""
        if election_date and any(d == election_date for _, d in imported_elections):
            note = "  (that election is imported from its ZIP)"
        print(f"   not imported (CSV copy/reference): {filename}{note}")
    return [f"{c} {d} {f}" for c, d, f in elections]


def check_elections(connection: sqlite3.Connection) -> list[dict]:
    imported = {
        (row["category"], row["election_date"])
        for row in connection.execute("SELECT DISTINCT category, election_date FROM election_results")
    }
    ledger = {
        (row["category"], row["election_date"]): (row["status"], row["last_error"])
        for row in connection.execute(
            "SELECT category, election_date, status, last_error FROM official_reconciliation_runs"
        )
    }
    # Only these categories are reconciled with the website (see app/reconcile_all.py).
    reconcilable = {"camera", "senato", "europee", "regionali", "comunali"}
    expected = sorted(key for key in imported if key[0] in reconcilable)
    statuses = Counter(ledger.get(key, ("never run", None))[0] for key in expected)
    print(f"\n2. ELECTIONS: {len(expected)} reconcilable elections imported; ledger: {dict(statuses)}")
    for key in expected:
        status, error = ledger.get(key, ("never run", None))
        if status not in ("complete", "unavailable"):
            print(f"   {key[0]:10} {key[1]} {status} {error or ''}")
        elif status == "unavailable":
            print(f"   {key[0]:10} {key[1]} unavailable on the website (cannot be verified)")
    other = sorted({key[0] for key in imported} - reconcilable)
    if other:
        print(f"   not reconciled by design (no website comparison): {', '.join(other)}")
    return [{"category": c, "election_date": d, "ledger": ledger.get((c, d), ("never run", None))[0]}
            for c, d in expected]


def check_municipalities(connection: sqlite3.Connection, elections: list[dict]) -> None:
    queue: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for row in connection.execute(
        "SELECT category, election_date, status, COUNT(*) n FROM official_verification_queue "
        "GROUP BY category, election_date, status"
    ):
        queue[(row["category"], row["election_date"])][row["status"]] = row["n"]
    # A pending entry is stale when the same municipality was verified under another
    # key (entries seeded before keys carried the constituency or region).
    verified_names: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in connection.execute(
        "SELECT category, election_date, municipality_key FROM official_municipality_verifications"
    ):
        verified_names[(row["category"], row["election_date"])].add(row["municipality_key"].split("|")[-1])
    for row in connection.execute(
        "SELECT category, election_date, municipality_key FROM official_verification_queue WHERE status='pending'"
    ):
        key = (row["category"], row["election_date"])
        if row["municipality_key"].split("|")[-1] in verified_names[key]:
            queue[key]["pending"] -= 1
            queue[key]["stale"] += 1
    outcomes: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for row in connection.execute(
        "SELECT category, election_date, status, COUNT(*) n FROM official_municipality_verifications "
        "GROUP BY category, election_date, status"
    ):
        outcomes[(row["category"], row["election_date"])][row["status"]] = row["n"]
    totals = Counter()
    print("\n3. MUNICIPALITIES (per election: queued / verified on the website / outcome)")
    print(f"   {'election':22} {'queued':>7} {'verified':>8} {'stale':>6} {'pending':>7} {'failed':>6} "
          f"{'exact':>7} {'differs':>7} {'no local':>8}")
    for election in elections:
        key = (election["category"], election["election_date"])
        q, o = queue[key], outcomes[key]
        queued = sum(q.values())
        election.update(
            queued=queued, verified=q["verified"] + q["partial"], stale=q["stale"], pending=q["pending"], failed=q["failed"],
            exact=o["exact_match"] + o["within_tolerance"], differs=o["mismatch"], no_local=o["local_data_missing"],
        )
        for field in ("queued", "verified", "stale", "pending", "failed", "exact", "differs", "no_local"):
            totals[field] += election[field]
        flag = "  <--" if election["pending"] or election["failed"] or election["ledger"] not in ("complete", "unavailable") else ""
        print(f"   {key[0][:9]:9} {key[1]} {queued:7} {election['verified']:8} {election['stale']:6} {election['pending']:7} "
              f"{election['failed']:6} {election['exact']:7} {election['differs']:7} {election['no_local']:8}{flag}")
    print(f"   {'TOTAL':22} {totals['queued']:7} {totals['verified']:8} {totals['stale']:6} {totals['pending']:7} {totals['failed']:6} "
          f"{totals['exact']:7} {totals['differs']:7} {totals['no_local']:8}")
    print("   'differs' counts municipalities whose website figures differ from Open Data in any field or list;")
    print("   it includes list-name spelling differences (e.g. 'FED.DEI VERDI'), not only missing data.")
    print("   'stale' = pending entries whose municipality was verified under another key (not missing data).")


def check_pieces(connection: sqlite3.Connection) -> None:
    """Recompute, from the stored website pages, each municipality's colleges against the law."""
    from app.district_registry import legal_colleges, page_college_number, registry_table
    from app.label_corrections import page_municipality
    from app.schemas import PageResult

    codes = {"camera": "C", "senato": "S"}
    elections = sorted(
        (row["category"], row["election_date"])
        for row in connection.execute(
            "SELECT DISTINCT category, election_date FROM election_results WHERE category IN ('camera','senato')"
        )
        if registry_table(row["category"], int(row["election_date"][:4])) is not None
    )
    print("\n4. PIECES OF SPLIT MUNICIPALITIES (website pages vs the law's colleges)")
    if not elections:
        print("   no election is covered by a college registry")
        return
    for category, election_date in elections:
        year = int(election_date[:4])
        pages: dict[tuple[str | None, str | None], set[int | None]] = defaultdict(set)
        for (payload,) in connection.execute(
            "SELECT payload_json FROM page_snapshots WHERE election_code=? AND election_date=?",
            (codes[category], election_date),
        ):
            page = PageResult.model_validate_json(payload)
            geography = page.geography.model_dump()
            area = geography.get("circoscrizione") if category == "camera" else geography.get("regione")
            pages[(area, page_municipality(category, page))].add(
                page_college_number(category, year, geography.get("collegio"), geography.get("query_codes", {}))
            )
        counts, problems = Counter(), []
        for (area, municipality), found in sorted(pages.items(), key=lambda item: str(item[0])):
            legal = legal_colleges(category=category, year=year, municipality=municipality or "", geography=area)
            law = set(legal["collegi"]) if legal else set()
            if not law:
                counts["not_in_registry"] += 1
            elif law == found:
                counts["pass"] += 1
            else:
                counts["mismatch"] += 1
                problems.append((area, municipality, sorted(law), sorted(n for n in found if n is not None)))
        split = sum(1 for found in pages.values() if len(found) > 1)
        print(f"   {category:7} {election_date} {dict(counts)}  (municipalities on several pages: {split})")
        for area, municipality, law, found in problems:
            print(f"      mismatch {municipality} ({area}): law {law}, website {found}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Report dataset completeness (read-only).")
    parser.add_argument("--database", type=Path)
    parser.add_argument("--offline", action="store_true", help="skip the catalogue download")
    parser.add_argument("--csv", type=Path, help="write the per-election table to this file")
    args = parser.parse_args()
    settings = Settings.from_environment()
    path = working_database_path(args.database, settings.database_path)
    if not path.exists():
        raise SystemExit(f"No database at {path}; pass --database with the working copy.")
    print(f"database: {path} (read-only)")
    connection = connect(path)
    if args.offline:
        print("\n1. ARCHIVES: skipped (--offline)")
    else:
        check_archives(connection, settings)
    elections = check_elections(connection)
    check_municipalities(connection, elections)
    check_pieces(connection)
    if args.csv:
        with args.csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(elections[0]))
            writer.writeheader()
            writer.writerows(elections)
        print(f"\nper-election table written to {args.csv}")


if __name__ == "__main__":
    main()
