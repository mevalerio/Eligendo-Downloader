from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .archive import ArchiveRow, is_preference_file
from .electoral_laws import LAW_BY_ID, boundary_source, district_map_for
from .history import normalise_history_results
from .label_corrections import corrected_label_keys, corrected_municipality
from .schemas import CatalogueEntry, PageResult
from .source_corrections import drop_repeated_rows
from .utils import canonical_municipality, municipality_key_variants, place_key, slug


NATIONAL_ELECTION_CATEGORIES = (
    "assemblea_costituente",
    "camera",
    "senato",
    "europee",
    "referendum",
)


def geography_municipality_key(
    municipality: str,
    province: str | None = None,
    region: str | None = None,
    constituency: str | None = None,
) -> str:
    """Key a municipality by the most specific geography its source publishes.

    Chamber pages for 1994-2001 publish only the constituency, which still
    separates homonyms such as CASTRO in LOMBARDIA 2 and PUGLIA.
    """
    base = slug(municipality)
    if province:
        return f"p:{slug(province)}|{base}"
    if region:
        return f"r:{slug(region)}|{base}"
    if constituency:
        return f"c:{slug(constituency)}|{base}"
    return base


def geography_matches(
    row: Any,
    *,
    province: str | None,
    region: str | None,
    constituency: str | None,
) -> bool:
    """Whether a stored row lies in the requested geography.

    The most specific level both sides publish decides: province, else region,
    else constituency. Labels are compared with ``place_key``. A source that
    leaves the province empty (Open Data for some regional elections) is matched
    on its region instead of being dropped.
    """
    if not (province or region or constituency):
        return True
    for requested, actual in (
        (province, row["province"]),
        (region, row["region"]),
        (constituency, row["constituency"]),
    ):
        if requested and actual:
            return place_key(requested) == place_key(actual)
    return False


SCHEMA = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS catalogues (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL,
    election_date TEXT NOT NULL,
    filename TEXT NOT NULL,
    download_url TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    downloaded_at TEXT NOT NULL,
    file_count INTEGER NOT NULL,
    row_count INTEGER NOT NULL,
    UNIQUE(category, election_date, filename)
);

CREATE TABLE IF NOT EXISTS archive_rows (
    id INTEGER PRIMARY KEY,
    catalogue_id INTEGER NOT NULL REFERENCES catalogues(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    row_number INTEGER NOT NULL,
    region TEXT,
    circoscrizione TEXT,
    province TEXT,
    municipality TEXT,
    municipality_key TEXT,
    payload_json TEXT NOT NULL,
    UNIQUE(catalogue_id, file_name, row_number)
);

CREATE INDEX IF NOT EXISTS idx_archive_lookup
ON archive_rows(catalogue_id, municipality_key, province);

CREATE TABLE IF NOT EXISTS party_results (
    id INTEGER PRIMARY KEY,
    catalogue_id INTEGER NOT NULL REFERENCES catalogues(id) ON DELETE CASCADE,
    election_date TEXT NOT NULL,
    region TEXT,
    province TEXT,
    municipality TEXT NOT NULL,
    municipality_key TEXT NOT NULL,
    party TEXT NOT NULL,
    party_key TEXT NOT NULL,
    votes INTEGER NOT NULL,
    round INTEGER,
    candidate TEXT,
    seats INTEGER,
    source_file TEXT NOT NULL,
    source_row INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_party_results_year
ON party_results(election_date, municipality_key, party_key, round);

CREATE INDEX IF NOT EXISTS idx_party_results_catalogue
ON party_results(catalogue_id);

CREATE TABLE IF NOT EXISTS election_results (
    id INTEGER PRIMARY KEY,
    catalogue_id INTEGER NOT NULL REFERENCES catalogues(id) ON DELETE CASCADE,
    election_date TEXT NOT NULL,
    category TEXT NOT NULL,
    round INTEGER,
    region TEXT,
    constituency TEXT,
    province TEXT,
    municipality TEXT,
    municipality_key TEXT,
    country TEXT,
    college TEXT,
    question_number TEXT,
    question TEXT,
    result_type TEXT NOT NULL,
    subject TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    party TEXT,
    candidate TEXT,
    option TEXT,
    votes INTEGER NOT NULL,
    percentage REAL,
    seats INTEGER,
    electors INTEGER,
    male_electors INTEGER,
    voters INTEGER,
    male_voters INTEGER,
    turnout_percentage REAL,
    valid_votes INTEGER,
    valid_list_votes INTEGER,
    valid_candidate_votes INTEGER,
    blank_ballots INTEGER,
    invalid_ballots INTEGER,
    contested_ballots INTEGER,
    source_file TEXT NOT NULL,
    source_row INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_election_results_lookup
ON election_results(
    category, election_date, region, province, municipality_key,
    result_type, subject_key, round
);

CREATE INDEX IF NOT EXISTS idx_election_results_catalogue
ON election_results(catalogue_id);

CREATE TABLE IF NOT EXISTS page_snapshots (
    id INTEGER PRIMARY KEY,
    source_url TEXT NOT NULL,
    election_code TEXT,
    election_date TEXT NOT NULL,
    municipality TEXT,
    retrieved_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snapshot_lookup
ON page_snapshots(election_code, election_date, municipality);

CREATE TABLE IF NOT EXISTS official_municipality_verifications (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL,
    election_date TEXT NOT NULL,
    municipality TEXT NOT NULL,
    municipality_key TEXT NOT NULL,
    verified_at TEXT NOT NULL,
    status TEXT NOT NULL,
    complete_set INTEGER NOT NULL,
    official_pages INTEGER NOT NULL,
    official_electors INTEGER,
    official_voters INTEGER,
    official_valid_votes INTEGER,
    source_urls_json TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    completeness TEXT,
    UNIQUE(category, election_date, municipality_key)
);

CREATE INDEX IF NOT EXISTS idx_official_verification_lookup
ON official_municipality_verifications(
    category, election_date, municipality_key
);

CREATE TABLE IF NOT EXISTS official_municipality_results (
    id INTEGER PRIMARY KEY,
    verification_id INTEGER NOT NULL
        REFERENCES official_municipality_verifications(id) ON DELETE CASCADE,
    result_type TEXT NOT NULL,
    subject TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT -1,
    votes INTEGER,
    percentage REAL,
    seats INTEGER,
    payload_json TEXT NOT NULL,
    UNIQUE(verification_id, result_type, subject_key, round)
);

CREATE INDEX IF NOT EXISTS idx_official_municipality_results_lookup
ON official_municipality_results(verification_id, result_type, subject_key, round);

CREATE TABLE IF NOT EXISTS official_verification_queue (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL,
    election_date TEXT NOT NULL,
    round INTEGER NOT NULL DEFAULT -1,
    region TEXT,
    province TEXT,
    constituency TEXT,
    municipality TEXT NOT NULL,
    municipality_key TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    source_urls_json TEXT NOT NULL DEFAULT '[]',
    last_error TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(category, election_date, round, municipality_key)
);

CREATE INDEX IF NOT EXISTS idx_official_verification_queue_status
ON official_verification_queue(status, priority DESC, election_date, category);

CREATE TABLE IF NOT EXISTS official_parent_closures (
    id INTEGER PRIMARY KEY,
    category TEXT NOT NULL,
    election_date TEXT NOT NULL,
    parent_url TEXT NOT NULL,
    parent_label TEXT,
    constituency TEXT,
    level_codes_json TEXT NOT NULL,
    child_pages INTEGER NOT NULL,
    child_urls_json TEXT NOT NULL,
    parent_electors INTEGER,
    child_electors INTEGER,
    parent_voters INTEGER,
    child_voters INTEGER,
    parent_valid_votes INTEGER,
    child_valid_votes INTEGER,
    subjects_compared INTEGER NOT NULL,
    subjects_mismatched INTEGER NOT NULL,
    status TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE(category, election_date, parent_url)
);

CREATE TABLE IF NOT EXISTS official_reconciliation_runs (
    category TEXT NOT NULL,
    election_date TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    result_json TEXT NOT NULL DEFAULT '{}',
    last_error TEXT,
    PRIMARY KEY(category, election_date)
);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialise()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialise(self) -> None:
        with closing(self.connect()) as connection:
            connection.executescript(SCHEMA)
            result_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(official_municipality_results)"
                )
            }
            queue_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(official_verification_queue)"
                )
            }
            verification_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(official_municipality_verifications)"
                )
            }
            if "completeness" not in verification_columns:
                connection.execute(
                    "ALTER TABLE official_municipality_verifications "
                    "ADD COLUMN completeness TEXT"
                )
            if "constituency" not in queue_columns:
                connection.execute(
                    "ALTER TABLE official_verification_queue ADD COLUMN constituency TEXT"
                )
            if "round" not in result_columns:
                connection.execute(
                    "DROP INDEX IF EXISTS idx_official_municipality_results_lookup"
                )
                connection.execute(
                    "ALTER TABLE official_municipality_results "
                    "RENAME TO official_municipality_results_legacy"
                )
                connection.execute(
                    """CREATE TABLE official_municipality_results (
                           id INTEGER PRIMARY KEY,
                           verification_id INTEGER NOT NULL
                               REFERENCES official_municipality_verifications(id)
                               ON DELETE CASCADE,
                           result_type TEXT NOT NULL,
                           subject TEXT NOT NULL,
                           subject_key TEXT NOT NULL,
                           round INTEGER NOT NULL DEFAULT -1,
                           votes INTEGER,
                           percentage REAL,
                           seats INTEGER,
                           payload_json TEXT NOT NULL,
                           UNIQUE(
                               verification_id, result_type, subject_key, round
                           )
                       )"""
                )
                connection.execute(
                    """INSERT INTO official_municipality_results(
                           id, verification_id, result_type, subject,
                           subject_key, round, votes, percentage, seats,
                           payload_json
                       )
                       SELECT id, verification_id, result_type, subject,
                              subject_key, -1, votes, percentage, seats,
                              payload_json
                         FROM official_municipality_results_legacy"""
                )
                connection.execute(
                    "DROP TABLE official_municipality_results_legacy"
                )
                connection.execute(
                    """CREATE INDEX idx_official_municipality_results_lookup
                       ON official_municipality_results(
                           verification_id, result_type, subject_key, round
                       )"""
                )
            legacy = connection.execute(
                """SELECT v.id, v.payload_json
                     FROM official_municipality_verifications v
                    WHERE NOT EXISTS (
                        SELECT 1 FROM official_municipality_results r
                         WHERE r.verification_id=v.id
                    )"""
            ).fetchall()
            for verification in legacy:
                payload = json.loads(verification["payload_json"])
                results = payload.get("risultati_ufficiali") or [
                    {
                        "tipo_risultato": "list",
                        "soggetto": row["partito_ufficiale"],
                        "voti": row["voti_ufficiali"],
                        "percentuale": None,
                        "seggi": None,
                    }
                    for row in payload.get("partiti", [])
                    if row.get("partito_ufficiale") is not None
                ]
                connection.executemany(
                    """INSERT OR IGNORE INTO official_municipality_results(
                           verification_id, result_type, subject, subject_key,
                           round, votes, percentage, seats, payload_json
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            verification["id"],
                            row["tipo_risultato"],
                            row["soggetto"],
                            slug(row["soggetto"]),
                            row.get("turno") or -1,
                            row.get("voti"),
                            row.get("percentuale"),
                            row.get("seggi"),
                            json.dumps(row, ensure_ascii=False),
                        )
                        for row in results
                    ],
                )
            connection.commit()

    def store_snapshot(self, result: PageResult) -> int:
        payload = result.model_dump_json()
        with closing(self.connect()) as connection:
            cursor = connection.execute(
                """
                INSERT INTO page_snapshots(
                    source_url, election_code, election_date, municipality,
                    retrieved_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    result.source_url,
                    result.election.code,
                    result.election.date.isoformat(),
                    result.geography.comune,
                    result.retrieved_at.isoformat(),
                    payload,
                ),
            )
            connection.commit()
            return int(cursor.lastrowid)

    def latest_snapshot(self, source_url: str) -> PageResult | None:
        """Return the newest parsed page for a URL without another web request."""
        with closing(self.connect()) as connection:
            row = connection.execute(
                """SELECT payload_json FROM page_snapshots
                   WHERE source_url=? ORDER BY retrieved_at DESC, id DESC LIMIT 1""",
                (source_url,),
            ).fetchone()
        return PageResult.model_validate_json(row["payload_json"]) if row else None

    def store_official_municipality_verification(
        self, result: dict[str, Any]
    ) -> int:
        summary = {
            row["campo"]: row["ufficiale"] for row in result["riepilogo"]
        }
        verified_at = datetime.now(timezone.utc).isoformat()
        verification_key = geography_municipality_key(
            result["comune"],
            result.get("provincia"),
            result.get("regione"),
            result.get("circoscrizione"),
        )
        with closing(self.connect()) as connection:
            connection.execute(
                """
                INSERT INTO official_municipality_verifications(
                    category, election_date, municipality, municipality_key,
                    verified_at, status, complete_set, official_pages, official_electors,
                    official_voters, official_valid_votes, source_urls_json,
                    payload_json, completeness
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category, election_date, municipality_key) DO UPDATE SET
                    municipality=excluded.municipality,
                    verified_at=excluded.verified_at,
                    status=excluded.status,
                    complete_set=excluded.complete_set,
                    official_pages=excluded.official_pages,
                    official_electors=excluded.official_electors,
                    official_voters=excluded.official_voters,
                    official_valid_votes=excluded.official_valid_votes,
                    source_urls_json=excluded.source_urls_json,
                    payload_json=excluded.payload_json,
                    completeness=excluded.completeness
                """,
                (
                    result["tipo_elezione"],
                    result["data"].isoformat(),
                    result["comune"],
                    verification_key,
                    verified_at,
                    result["stato"],
                    int(bool(result["insieme_completo"])),
                    result["pagine_ufficiali"],
                    summary.get("aventi_diritto"),
                    summary.get("votanti"),
                    summary.get("voti_validi"),
                    json.dumps(result["source_urls"], ensure_ascii=False),
                    json.dumps(result, ensure_ascii=False, default=str),
                    result.get("completezza"),
                ),
            )
            verification_id = int(
                connection.execute(
                    """SELECT id FROM official_municipality_verifications
                       WHERE category=? AND election_date=? AND municipality_key=?""",
                    (
                        result["tipo_elezione"],
                        result["data"].isoformat(),
                        verification_key,
                    ),
                ).fetchone()["id"]
            )
            connection.execute(
                "DELETE FROM official_municipality_results WHERE verification_id=?",
                (verification_id,),
            )
            connection.executemany(
                """INSERT INTO official_municipality_results(
                       verification_id, result_type, subject, subject_key,
                       round, votes, percentage, seats, payload_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        verification_id,
                        row["tipo_risultato"],
                        row["soggetto"],
                        slug(row["soggetto"]),
                        row.get("turno") or -1,
                        row.get("voti"),
                        row.get("percentuale"),
                        row.get("seggi"),
                        json.dumps(row, ensure_ascii=False),
                    )
                    for row in result.get("risultati_ufficiali", [])
                ],
            )
            connection.execute(
                """UPDATE official_verification_queue
                      SET status=?, attempts=attempts+1, source_urls_json=?,
                          last_error=NULL, updated_at=?
                    WHERE category=? AND election_date=?
                      AND municipality_key=?""",
                (
                    "verified" if result["insieme_completo"] else "partial",
                    json.dumps(result["source_urls"], ensure_ascii=False),
                    verified_at,
                    result["tipo_elezione"],
                    result["data"].isoformat(),
                    verification_key,
                ),
            )
            connection.commit()
            return verification_id

    def seed_official_verification_queue(
        self, *, category: str, election_date: date
    ) -> int:
        """Create resumable municipality work items from imported ZIP rows."""
        with closing(self.connect()) as connection:
            rows = connection.execute(
                """SELECT region, province, constituency, municipality, round,
                          college AS college_label,
                          MAX(COALESCE(voters, 0)) AS voters,
                          COUNT(DISTINCT college) AS college_parts
                     FROM election_results
                    WHERE category=? AND election_date=?
                      AND municipality IS NOT NULL
                    GROUP BY region, province, constituency, municipality, round, college""",
                (category, election_date.isoformat()),
            ).fetchall()
            now = datetime.now(timezone.utc).isoformat()
            work: dict[tuple[int | None, str], tuple[Any, ...]] = {}
            for row in rows:
                municipality = corrected_municipality(
                    row["municipality"],
                    category=category,
                    year=election_date.year,
                    geography=row["constituency"] or row["region"],
                    college_label=row["college_label"],
                )
                if not municipality:
                    continue
                municipality_key = geography_municipality_key(
                    municipality,
                    row["province"],
                    row["region"],
                    row["constituency"],
                )
                priority = min(int(row["voters"] or 0) // 10_000, 100)
                if municipality != row["municipality"] or row["college_parts"] > 1:
                    priority += 1000
                round_number = int(row["round"]) if row["round"] is not None else -1
                key = (round_number, municipality_key)
                candidate = (
                    category,
                    election_date.isoformat(),
                    round_number,
                    row["region"],
                    row["province"],
                    row["constituency"],
                    municipality,
                    municipality_key,
                    priority,
                    now,
                )
                previous = work.get(key)
                if previous is None or candidate[8] > previous[8]:
                    work[key] = candidate
            before = connection.total_changes
            connection.executemany(
                """INSERT INTO official_verification_queue(
                       category, election_date, round, region, province,
                       constituency, municipality, municipality_key, priority,
                       updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(category, election_date, round, municipality_key)
                   DO UPDATE SET
                       region=COALESCE(excluded.region, region),
                       province=COALESCE(excluded.province, province),
                       constituency=COALESCE(excluded.constituency, constituency),
                       municipality=excluded.municipality,
                       priority=MAX(priority, excluded.priority),
                       updated_at=excluded.updated_at""",
                work.values(),
            )
            # Pending items under keys that no longer exist (seeded before keys
            # carried the constituency or region) would stay pending for ever.
            current = {(round_number, key) for round_number, key in work}
            connection.executemany(
                "DELETE FROM official_verification_queue WHERE id=?",
                [
                    (row["id"],)
                    for row in connection.execute(
                        """SELECT id, round, municipality_key FROM official_verification_queue
                            WHERE category=? AND election_date=? AND status='pending'""",
                        (category, election_date.isoformat()),
                    ).fetchall()
                    if (row["round"], row["municipality_key"]) not in current
                ],
            )
            connection.execute(
                """UPDATE official_verification_queue AS q
                      SET status=(
                              SELECT CASE WHEN v.complete_set=1
                                          THEN 'verified' ELSE 'partial' END
                                FROM official_municipality_verifications v
                               WHERE v.category=q.category
                                 AND v.election_date=q.election_date
                                 AND v.municipality_key=q.municipality_key
                          ),
                          source_urls_json=(
                              SELECT v.source_urls_json
                                FROM official_municipality_verifications v
                               WHERE v.category=q.category
                                 AND v.election_date=q.election_date
                                 AND v.municipality_key=q.municipality_key
                          ),
                          updated_at=(
                              SELECT v.verified_at
                                FROM official_municipality_verifications v
                               WHERE v.category=q.category
                                 AND v.election_date=q.election_date
                                 AND v.municipality_key=q.municipality_key
                          )
                    WHERE q.category=? AND q.election_date=?
                      AND EXISTS (
                              SELECT 1 FROM official_municipality_verifications v
                               WHERE v.category=q.category
                                 AND v.election_date=q.election_date
                                 AND v.municipality_key=q.municipality_key
                          )""",
                (category, election_date.isoformat()),
            )
            legacy_verifications = connection.execute(
                """SELECT municipality_key, complete_set, source_urls_json,
                          verified_at
                     FROM official_municipality_verifications
                    WHERE category=? AND election_date=?
                      AND instr(municipality_key, ':')=0""",
                (category, election_date.isoformat()),
            ).fetchall()
            for verification in legacy_verifications:
                matches = connection.execute(
                    """SELECT id FROM official_verification_queue
                       WHERE category=? AND election_date=?
                         AND (municipality_key=? OR municipality_key LIKE ?)""",
                    (
                        category,
                        election_date.isoformat(),
                        verification["municipality_key"],
                        f"%|{verification['municipality_key']}",
                    ),
                ).fetchall()
                if len(matches) == 1:
                    connection.execute(
                        """UPDATE official_verification_queue
                              SET status=?, source_urls_json=?, updated_at=?
                            WHERE id=?""",
                        (
                            "verified" if verification["complete_set"] else "partial",
                            verification["source_urls_json"],
                            verification["verified_at"],
                            matches[0]["id"],
                        ),
                    )
            inserted_or_updated = connection.total_changes - before
            connection.commit()
            return inserted_or_updated

    def official_verification_queue(
        self,
        *,
        category: str | None,
        election_date: date | None,
        status: str | None,
        limit: int,
        offset: int,
    ) -> tuple[int, list[dict[str, Any]]]:
        clauses = ["1=1"]
        parameters: list[Any] = []
        if category:
            clauses.append("category=?")
            parameters.append(category)
        if election_date:
            clauses.append("election_date=?")
            parameters.append(election_date.isoformat())
        if status:
            clauses.append("status=?")
            parameters.append(status)
        where = " AND ".join(clauses)
        with closing(self.connect()) as connection:
            count = int(
                connection.execute(
                    f"SELECT COUNT(*) AS n FROM official_verification_queue WHERE {where}",
                    parameters,
                ).fetchone()["n"]
            )
            rows = connection.execute(
                f"""SELECT * FROM official_verification_queue
                     WHERE {where}
                     ORDER BY priority DESC, election_date, category, municipality
                     LIMIT ? OFFSET ?""",
                [*parameters, limit, offset],
            ).fetchall()
        return count, [
            {
                "id": row["id"],
                "tipo_elezione": row["category"],
                "data": row["election_date"],
                "turno": None if row["round"] == -1 else row["round"],
                "regione": row["region"],
                "provincia": row["province"],
                "circoscrizione": row["constituency"],
                "comune": row["municipality"],
                "priorita": row["priority"],
                "stato": row["status"],
                "tentativi": row["attempts"],
                "fonti": json.loads(row["source_urls_json"]),
                "ultimo_errore": row["last_error"],
                "aggiornato_il": row["updated_at"],
            }
            for row in rows
        ]

    def store_parent_closures(
        self,
        *,
        category: str,
        election_date: date,
        closures: list[dict[str, Any]],
    ) -> int:
        """Replace one election's parent-page closure checks."""
        checked_at = datetime.now(timezone.utc).isoformat()
        with closing(self.connect()) as connection:
            connection.execute(
                "DELETE FROM official_parent_closures WHERE category=? AND election_date=?",
                (category, election_date.isoformat()),
            )
            connection.executemany(
                """INSERT INTO official_parent_closures(
                       category, election_date, parent_url, parent_label,
                       constituency, level_codes_json, child_pages,
                       child_urls_json, parent_electors, child_electors,
                       parent_voters, child_voters, parent_valid_votes,
                       child_valid_votes, subjects_compared,
                       subjects_mismatched, status, checked_at, payload_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        category,
                        election_date.isoformat(),
                        row["parent_url"],
                        row["parent_label"],
                        row["constituency"],
                        json.dumps(row["level_codes"], ensure_ascii=False),
                        len(row["child_urls"]),
                        json.dumps(row["child_urls"], ensure_ascii=False),
                        row["parent_electors"],
                        row["child_electors"],
                        row["parent_voters"],
                        row["child_voters"],
                        row["parent_valid_votes"],
                        row["child_valid_votes"],
                        row["subjects_compared"],
                        row["subjects_mismatched"],
                        row["status"],
                        checked_at,
                        json.dumps(row, ensure_ascii=False, default=str),
                    )
                    for row in closures
                ],
            )
            connection.commit()
        return len(closures)

    def parent_closures_for_children(
        self, *, category: str, election_date: date, child_urls: list[str]
    ) -> dict[str, dict[str, Any]]:
        """Map each municipality page URL to the closure of its parent page."""
        found: dict[str, dict[str, Any]] = {}
        with closing(self.connect()) as connection:
            for url in child_urls:
                row = connection.execute(
                    """SELECT payload_json FROM official_parent_closures
                        WHERE category=? AND election_date=?
                          AND EXISTS (
                              SELECT 1 FROM json_each(child_urls_json)
                               WHERE json_each.value = ?
                          )""",
                    (category, election_date.isoformat(), url),
                ).fetchone()
                if row is not None:
                    found[url] = json.loads(row["payload_json"])
        return found

    def parent_closures(
        self, *, category: str, election_date: date
    ) -> list[dict[str, Any]]:
        with closing(self.connect()) as connection:
            rows = connection.execute(
                """SELECT payload_json FROM official_parent_closures
                    WHERE category=? AND election_date=?
                    ORDER BY parent_url""",
                (category, election_date.isoformat()),
            ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def store_reconciliation_run(
        self,
        *,
        category: str,
        election_date: date,
        status: str,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with closing(self.connect()) as connection:
            existing = connection.execute(
                """SELECT started_at FROM official_reconciliation_runs
                   WHERE category=? AND election_date=?""",
                (category, election_date.isoformat()),
            ).fetchone()
            started_at = (
                now if status == "running" or existing is None else existing["started_at"]
            )
            completed_at = now if status in {"complete", "unavailable", "failed"} else None
            connection.execute(
                """INSERT INTO official_reconciliation_runs(
                       category, election_date, status, started_at,
                       completed_at, result_json, last_error
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(category, election_date) DO UPDATE SET
                       status=excluded.status,
                       started_at=excluded.started_at,
                       completed_at=excluded.completed_at,
                       result_json=excluded.result_json,
                       last_error=excluded.last_error""",
                (
                    category,
                    election_date.isoformat(),
                    status,
                    started_at,
                    completed_at,
                    json.dumps(result or {}, ensure_ascii=False),
                    error,
                ),
            )
            connection.commit()

    def reconciliation_run_statuses(self) -> dict[tuple[str, str], str]:
        with closing(self.connect()) as connection:
            rows = connection.execute(
                "SELECT category, election_date, status FROM official_reconciliation_runs"
            ).fetchall()
        return {
            (row["category"], row["election_date"]): row["status"] for row in rows
        }

    def imported_elections(
        self, categories: tuple[str, ...]
    ) -> list[tuple[str, date]]:
        """List election/category pairs that have normalised ZIP results."""
        placeholders = ",".join("?" for _ in categories)
        with closing(self.connect()) as connection:
            rows = connection.execute(
                f"""SELECT DISTINCT category, election_date
                       FROM election_results
                      WHERE category IN ({placeholders})
                      ORDER BY election_date, category""",
                categories,
            ).fetchall()
        return [
            (row["category"], date.fromisoformat(row["election_date"]))
            for row in rows
        ]

    def official_municipality_verifications(
        self,
        *,
        municipality: str,
        categories: tuple[str, ...],
        province: str | None = None,
        region: str | None = None,
        constituency: str | None = None,
    ) -> dict[tuple[str, str], dict[str, Any]]:
        placeholders = ",".join("?" for _ in categories)
        legacy_key = slug(municipality)
        geography_key = geography_municipality_key(municipality, province, region)
        constituency_key = (
            geography_municipality_key(municipality, constituency=constituency)
            if constituency
            else legacy_key
        )
        with closing(self.connect()) as connection:
            rows = connection.execute(
                f"""
                SELECT *
                FROM official_municipality_verifications
                WHERE municipality_key IN (?, ?, ?)
                  AND category IN ({placeholders})
                ORDER BY verified_at DESC
                """,
                (geography_key, constituency_key, legacy_key, *categories),
            ).fetchall()
        verifications: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            if row["municipality_key"] == legacy_key and (province or region):
                payload = json.loads(row["payload_json"])
                source_geography = (
                    payload.get("provincia") if province else payload.get("regione")
                )
                requested_geography = province or region
                if slug(source_geography or "") != slug(requested_geography or ""):
                    continue
            key = row["category"], row["election_date"]
            verifications.setdefault(
                key,
                {
                    "stato": row["status"],
                    "insieme_completo": bool(row["complete_set"]),
                    "pagine": int(row["official_pages"]),
                    "aventi_diritto": row["official_electors"],
                    "votanti": row["official_voters"],
                    "voti_validi": row["official_valid_votes"],
                    "fonti": json.loads(row["source_urls_json"]),
                    "verificato_il": row["verified_at"],
                },
            )
        return verifications

    def replace_archive(
        self,
        entry: CatalogueEntry,
        *,
        sha256: str,
        rows: list[ArchiveRow],
    ) -> int:
        if not entry.election_date:
            raise ValueError("The catalogue entry has no election date.")
        file_count = len({row.file_name for row in rows})
        downloaded_at = datetime.now(timezone.utc).isoformat()
        with closing(self.connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO catalogues(
                    category, election_date, filename, download_url, sha256,
                    downloaded_at, file_count, row_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category, election_date, filename) DO UPDATE SET
                    download_url=excluded.download_url,
                    sha256=excluded.sha256,
                    downloaded_at=excluded.downloaded_at,
                    file_count=excluded.file_count,
                    row_count=excluded.row_count
                """,
                (
                    entry.category,
                    entry.election_date.isoformat(),
                    entry.filename,
                    entry.download_url,
                    sha256,
                    downloaded_at,
                    file_count,
                    len(rows),
                ),
            )
            catalogue_id = int(
                connection.execute(
                    """
                    SELECT id FROM catalogues
                    WHERE category=? AND election_date=? AND filename=?
                    """,
                    (entry.category, entry.election_date.isoformat(), entry.filename),
                ).fetchone()["id"]
            )
            connection.execute(
                "DELETE FROM archive_rows WHERE catalogue_id=?", (catalogue_id,)
            )
            connection.execute(
                "DELETE FROM party_results WHERE catalogue_id=?", (catalogue_id,)
            )
            connection.execute(
                "DELETE FROM election_results WHERE catalogue_id=?", (catalogue_id,)
            )
            connection.executemany(
                """
                INSERT INTO archive_rows(
                    catalogue_id, file_name, row_number, region, circoscrizione,
                    province, municipality, municipality_key, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        catalogue_id,
                        row.file_name,
                        row.row_number,
                        row.region,
                        row.circoscrizione,
                        row.province,
                        row.municipality,
                        row.municipality_key,
                        json.dumps(row.payload, ensure_ascii=False, separators=(",", ":")),
                    )
                    for row in rows
                ),
            )
            history_results = drop_repeated_rows(
                normalise_history_results(
                    rows,
                    category=entry.category,
                    election_date=entry.election_date,
                )
            )
            connection.executemany(
                """
                INSERT INTO election_results(
                    catalogue_id, election_date, category, round, region,
                    constituency, province, municipality, municipality_key,
                    country, college, question_number, question, result_type,
                    subject, subject_key, party, candidate, option, votes,
                    percentage, seats, electors, male_electors, voters,
                    male_voters, turnout_percentage, valid_votes,
                    valid_list_votes, valid_candidate_votes, blank_ballots,
                    invalid_ballots, contested_ballots, source_file, source_row
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    (
                        catalogue_id,
                        result.election_date.isoformat(),
                        result.category,
                        result.round,
                        result.region,
                        result.constituency,
                        result.province,
                        result.municipality,
                        result.municipality_key,
                        result.country,
                        result.college,
                        result.question_number,
                        result.question,
                        result.result_type,
                        result.subject,
                        result.subject_key,
                        result.party,
                        result.candidate,
                        result.option,
                        result.votes,
                        result.percentage,
                        result.seats,
                        result.electors,
                        result.male_electors,
                        result.voters,
                        result.male_voters,
                        result.turnout_percentage,
                        result.valid_votes,
                        result.valid_list_votes,
                        result.valid_candidate_votes,
                        result.blank_ballots,
                        result.invalid_ballots,
                        result.contested_ballots,
                        result.source_file,
                        result.source_row,
                    )
                    for result in history_results
                ),
            )
            party_results = [
                result
                for result in history_results
                if (
                    entry.category == "comunali"
                    and result.result_type == "list"
                    and result.municipality
                    and result.party
                )
            ]
            connection.executemany(
                """
                INSERT INTO party_results(
                    catalogue_id, election_date, region, province, municipality,
                    municipality_key, party, party_key, votes, round, candidate,
                    seats, source_file, source_row
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        catalogue_id,
                        result.election_date.isoformat(),
                        result.region,
                        result.province,
                        result.municipality,
                        result.municipality_key or slug(result.municipality),
                        result.party,
                        result.subject_key,
                        result.votes,
                        result.round,
                        result.candidate,
                        result.seats,
                        result.source_file,
                        result.source_row,
                    )
                    for result in party_results
                ),
            )
            connection.commit()
        return catalogue_id

    def party_result_count(self, catalogue_id: int) -> int:
        with closing(self.connect()) as connection:
            return int(
                connection.execute(
                    "SELECT COUNT(*) AS n FROM party_results WHERE catalogue_id=?",
                    (catalogue_id,),
                ).fetchone()["n"]
            )

    def election_result_count(self, catalogue_id: int) -> int:
        with closing(self.connect()) as connection:
            return int(
                connection.execute(
                    "SELECT COUNT(*) AS n FROM election_results WHERE catalogue_id=?",
                    (catalogue_id,),
                ).fetchone()["n"]
            )

    def archive_is_normalised(self, entry: CatalogueEntry) -> bool:
        if entry.election_date is None:
            return False
        with closing(self.connect()) as connection:
            row = connection.execute(
                """
                SELECT c.id,
                       EXISTS(
                           SELECT 1 FROM election_results e
                           WHERE e.catalogue_id = c.id
                       ) AS has_results
                FROM catalogues c
                WHERE c.category=? AND c.election_date=? AND c.filename=?
                """,
                (
                    entry.category,
                    entry.election_date.isoformat(),
                    entry.filename,
                ),
            ).fetchone()
        return bool(row and row["has_results"])

    @staticmethod
    def _history_filters(
        *,
        category: str | None,
        year: int | None,
        election_date: date | None,
        region: str | None,
        province: str | None,
        municipality: str | None,
        result_type: str | None,
        subject: str | None,
        round_number: int | None,
    ) -> tuple[str, list[Any]]:
        clauses = ["1 = 1"]
        parameters: list[Any] = []
        if category:
            clauses.append("e.category = ?")
            parameters.append(category)
        if year is not None:
            clauses.append("substr(e.election_date, 1, 4) = ?")
            parameters.append(str(year))
        if election_date is not None:
            clauses.append("e.election_date = ?")
            parameters.append(election_date.isoformat())
        if region:
            clauses.append("e.region = ? COLLATE NOCASE")
            parameters.append(region)
        if province:
            clauses.append("e.province = ? COLLATE NOCASE")
            parameters.append(province)
        if municipality:
            clauses.append("e.municipality_key = ?")
            parameters.append(slug(municipality))
        if result_type:
            clauses.append("e.result_type = ?")
            parameters.append(result_type)
        if subject:
            clauses.append("e.subject_key = ?")
            parameters.append(slug(subject))
        if round_number is not None:
            clauses.append("e.round = ?")
            parameters.append(round_number)
        return " AND ".join(clauses), parameters

    @staticmethod
    def _history_row(record: sqlite3.Row) -> dict[str, Any]:
        municipality = record["municipality"]
        province = record["province"]
        region = record["region"]
        if municipality is None:
            geography_status = "non_municipal"
        elif province and region:
            geography_status = "region_province_municipality"
        elif province:
            geography_status = "province_municipality"
        elif region:
            geography_status = "region_municipality_incomplete"
        else:
            geography_status = "municipality_incomplete"
        municipality_election_key = (
            "|".join(
                (
                    record["election_date"],
                    slug(province),
                    slug(municipality),
                )
            )
            if municipality and province
            else None
        )
        return {
            "tipo_elezione": record["category"],
            "data": record["election_date"],
            "turno": record["round"],
            "regione": region,
            "circoscrizione": record["constituency"],
            "provincia": province,
            "comune": municipality,
            "chiave_comune_tornata": municipality_election_key,
            "stato_localizzazione": geography_status,
            "nazione": record["country"],
            "collegio": record["college"],
            "numero_quesito": record["question_number"],
            "quesito": record["question"],
            "tipo_risultato": record["result_type"],
            "soggetto": record["subject"],
            "partito": record["party"],
            "candidato": record["candidate"],
            "opzione_referendum": record["option"],
            "voti": record["votes"],
            "percentuale": record["percentage"],
            "seggi": record["seats"],
            "elettori": record["electors"],
            "elettori_maschi": record["male_electors"],
            "votanti": record["voters"],
            "votanti_maschi": record["male_voters"],
            "affluenza_pct": record["turnout_percentage"],
            "voti_validi": record["valid_votes"],
            "voti_validi_liste": record["valid_list_votes"],
            "voti_validi_candidato": record["valid_candidate_votes"],
            "schede_bianche": record["blank_ballots"],
            "schede_non_valide": record["invalid_ballots"],
            "schede_contestate": record["contested_ballots"],
            "fonte_url": record["download_url"],
            "fonte_file": record["source_file"],
            "fonte_riga": record["source_row"],
            "sha256": record["sha256"],
        }

    def query_election_results(
        self,
        *,
        category: str | None,
        year: int | None,
        election_date: date | None,
        region: str | None,
        province: str | None,
        municipality: str | None,
        result_type: str | None,
        subject: str | None,
        round_number: int | None,
        limit: int,
        offset: int,
    ) -> tuple[int, list[dict[str, Any]]]:
        where, parameters = self._history_filters(
            category=category,
            year=year,
            election_date=election_date,
            region=region,
            province=province,
            municipality=municipality,
            result_type=result_type,
            subject=subject,
            round_number=round_number,
        )
        with closing(self.connect()) as connection:
            count = int(
                connection.execute(
                    f"SELECT COUNT(*) AS n FROM election_results e WHERE {where}",
                    parameters,
                ).fetchone()["n"]
            )
            selected = connection.execute(
                f"""
                SELECT e.*, c.download_url, c.sha256
                FROM election_results e
                JOIN catalogues c ON c.id = e.catalogue_id
                WHERE {where}
                ORDER BY e.election_date, e.category, e.region, e.province,
                         e.municipality, e.question_number, e.result_type,
                         e.subject, e.source_file, e.source_row
                LIMIT ? OFFSET ?
                """,
                [*parameters, limit, offset],
            ).fetchall()
        return count, [self._history_row(record) for record in selected]

    def iter_election_results(
        self,
        *,
        category: str | None,
        year: int | None,
        election_date: date | None,
        region: str | None,
        province: str | None,
        municipality: str | None,
        result_type: str | None,
        subject: str | None,
        round_number: int | None,
    ):
        where, parameters = self._history_filters(
            category=category,
            year=year,
            election_date=election_date,
            region=region,
            province=province,
            municipality=municipality,
            result_type=result_type,
            subject=subject,
            round_number=round_number,
        )
        connection = self.connect()
        try:
            cursor = connection.execute(
                f"""
                SELECT e.*, c.download_url, c.sha256
                FROM election_results e
                JOIN catalogues c ON c.id = e.catalogue_id
                WHERE {where}
                ORDER BY e.election_date, e.category, e.region, e.province,
                         e.municipality, e.question_number, e.result_type,
                         e.subject, e.source_file, e.source_row
                """,
                parameters,
            )
            for record in cursor:
                yield self._history_row(record)
        finally:
            connection.close()

    @staticmethod
    def _national_coverage_filters(
        *,
        category: str | None,
        year: int | None,
        election_date: date | None,
        region: str | None,
        province: str | None,
        municipality: str | None,
    ) -> tuple[str, list[Any]]:
        if category is not None and category not in NATIONAL_ELECTION_CATEGORIES:
            raise ValueError(
                "category must be one of: "
                + ", ".join(NATIONAL_ELECTION_CATEGORIES)
            )
        placeholders = ",".join("?" for _ in NATIONAL_ELECTION_CATEGORIES)
        clauses = [f"e.category IN ({placeholders})"]
        parameters: list[Any] = list(NATIONAL_ELECTION_CATEGORIES)
        if category:
            clauses.append("e.category = ?")
            parameters.append(category)
        if year is not None:
            clauses.append("substr(e.election_date, 1, 4) = ?")
            parameters.append(str(year))
        if election_date is not None:
            clauses.append("e.election_date = ?")
            parameters.append(election_date.isoformat())
        if region:
            clauses.append("e.region = ? COLLATE NOCASE")
            parameters.append(region)
        if province:
            clauses.append("e.province = ? COLLATE NOCASE")
            parameters.append(province)
        if municipality:
            clauses.append("e.municipality_key = ?")
            parameters.append(slug(municipality))
        return " AND ".join(clauses), parameters

    @staticmethod
    def _national_coverage_row(record: sqlite3.Row) -> dict[str, Any]:
        if record["municipality"]:
            level = "comune"
        elif record["province"]:
            level = "provincia"
        elif record["region"]:
            level = "regione"
        elif record["country"]:
            level = "nazione"
        else:
            level = "nazionale"
        return {
            "tipo_elezione": record["category"],
            "data": record["election_date"],
            "livello": level,
            "regione": record["region"],
            "circoscrizione": record["constituency"],
            "provincia": record["province"],
            "comune": record["municipality"],
            "nazione": record["country"],
            "collegio": record["college"],
            "turno": record["round"],
            "numero_quesito": record["question_number"],
            "righe": int(record["rows"]),
            "soggetti": int(record["subjects"]),
            "elettori": record["electors"],
            "votanti": record["voters"],
            "voti_validi": record["valid_votes"],
            "fonte_file": record["source_file"],
            "file_count": int(record["source_files"]),
            "fonte_url": record["download_url"],
            "sha256": record["sha256"],
        }

    def query_national_geography(
        self,
        *,
        category: str | None,
        year: int | None,
        election_date: date | None,
        region: str | None,
        province: str | None,
        municipality: str | None,
        limit: int,
        offset: int,
    ) -> tuple[int, list[dict[str, Any]]]:
        where, parameters = self._national_coverage_filters(
            category=category,
            year=year,
            election_date=election_date,
            region=region,
            province=province,
            municipality=municipality,
        )
        grouped = f"""
            SELECT e.catalogue_id, e.category, e.election_date,
                   e.region, e.constituency, e.province, e.municipality,
                   e.country, e.college, e.round, e.question_number,
                   GROUP_CONCAT(DISTINCT e.source_file) AS source_file,
                   COUNT(DISTINCT e.source_file) AS source_files,
                   COUNT(*) AS rows,
                   COUNT(DISTINCT e.subject_key) AS subjects,
                   MAX(e.electors) AS electors,
                   MAX(e.voters) AS voters,
                   MAX(e.valid_votes) AS valid_votes,
                   c.download_url, c.sha256
            FROM election_results e
            JOIN catalogues c ON c.id = e.catalogue_id
            WHERE {where}
            GROUP BY e.catalogue_id, e.category, e.election_date,
                     e.region, e.constituency, e.province, e.municipality,
                     e.country, e.college, e.round, e.question_number,
                     c.download_url, c.sha256
        """
        order = """
            ORDER BY election_date, category, region, province, municipality,
                     constituency, college, source_file, round, question_number
        """
        with closing(self.connect()) as connection:
            count = int(
                connection.execute(
                    f"SELECT COUNT(*) AS n FROM ({grouped}) geography",
                    parameters,
                ).fetchone()["n"]
            )
            selected = connection.execute(
                f"SELECT * FROM ({grouped}) geography {order} LIMIT ? OFFSET ?",
                [*parameters, limit, offset],
            ).fetchall()
        return count, [self._national_coverage_row(record) for record in selected]

    def iter_national_geography(
        self,
        *,
        category: str | None,
        year: int | None,
        election_date: date | None,
        region: str | None,
        province: str | None,
        municipality: str | None,
    ):
        where, parameters = self._national_coverage_filters(
            category=category,
            year=year,
            election_date=election_date,
            region=region,
            province=province,
            municipality=municipality,
        )
        connection = self.connect()
        try:
            cursor = connection.execute(
                f"""
                SELECT e.catalogue_id, e.category, e.election_date,
                       e.region, e.constituency, e.province, e.municipality,
                       e.country, e.college, e.round, e.question_number,
                       GROUP_CONCAT(DISTINCT e.source_file) AS source_file,
                       COUNT(DISTINCT e.source_file) AS source_files,
                       COUNT(*) AS rows,
                       COUNT(DISTINCT e.subject_key) AS subjects,
                       MAX(e.electors) AS electors,
                       MAX(e.voters) AS voters,
                       MAX(e.valid_votes) AS valid_votes,
                       c.download_url, c.sha256
                FROM election_results e
                JOIN catalogues c ON c.id = e.catalogue_id
                WHERE {where}
                GROUP BY e.catalogue_id, e.category, e.election_date,
                         e.region, e.constituency, e.province, e.municipality,
                         e.country, e.college, e.round, e.question_number,
                         c.download_url, c.sha256
                ORDER BY e.election_date, e.category, e.region, e.province,
                         e.municipality, e.constituency, e.college,
                         e.source_file, e.round, e.question_number
                """,
                parameters,
            )
            for record in cursor:
                yield self._national_coverage_row(record)
        finally:
            connection.close()

    def municipality_coverage(
        self, *, region: str, municipality: str
    ) -> list[dict[str, Any]]:
        municipality_key = slug(municipality)
        national_categories = (
            "assemblea_costituente",
            "camera",
            "senato",
            "europee",
            "referendum",
        )
        placeholders = ",".join("?" for _ in national_categories)
        with closing(self.connect()) as connection:
            selected = connection.execute(
                f"""
                SELECT c.category, c.election_date, c.filename, c.download_url,
                       c.sha256,
                       SUM(CASE WHEN e.municipality IS NOT NULL THEN 1 ELSE 0 END)
                           AS municipality_rows,
                       SUM(CASE WHEN e.municipality_key = ? THEN 1 ELSE 0 END)
                           AS target_rows,
                       SUM(
                           CASE
                               WHEN e.region = ? COLLATE NOCASE
                                 OR e.municipality_key = ?
                               THEN 1 ELSE 0
                           END
                       ) AS region_rows
                FROM catalogues c
                LEFT JOIN election_results e ON e.catalogue_id = c.id
                WHERE c.category IN ({placeholders})
                   OR EXISTS(
                       SELECT 1 FROM election_results ee
                       WHERE ee.catalogue_id = c.id
                         AND (
                             ee.region = ? COLLATE NOCASE
                             OR ee.municipality_key = ?
                         )
                   )
                GROUP BY c.id
                ORDER BY c.election_date, c.category, c.filename
                """,
                (
                    municipality_key,
                    region,
                    municipality_key,
                    *national_categories,
                    region,
                    municipality_key,
                ),
            ).fetchall()

        coverage = []
        for record in selected:
            if record["target_rows"]:
                status = "present"
            elif not record["municipality_rows"]:
                status = "not_available_at_municipality_level"
            else:
                status = "missing"
            coverage.append(
                {
                    "tipo_elezione": record["category"],
                    "data": record["election_date"],
                    "filename": record["filename"],
                    "regione": region,
                    "comune": municipality,
                    "stato": status,
                    "righe_comune": int(record["target_rows"] or 0),
                    "righe_livello_comunale": int(record["municipality_rows"] or 0),
                    "fonte_url": record["download_url"],
                    "sha256": record["sha256"],
                }
            )
        return coverage

    def municipality_election_audit(
        self,
        *,
        municipality: str,
        categories: tuple[str, ...] = ("camera", "senato"),
        voter_tolerance: float = 0.35,
        province: str | None = None,
        region: str | None = None,
        constituency: str | None = None,
    ) -> list[dict[str, Any]]:
        if not 0 <= voter_tolerance < 1:
            raise ValueError(
                "voter_tolerance must be greater than or equal to 0 and below 1."
            )
        requested_categories = categories
        reference_categories = tuple(
            dict.fromkeys((*categories, "camera", "senato"))
        )
        municipality_key = slug(canonical_municipality(municipality) or municipality)
        placeholders = ",".join("?" for _ in reference_categories)
        legacy_keys = municipality_key_variants(municipality) + corrected_label_keys(municipality)
        legacy_placeholders = ",".join("?" for _ in legacy_keys)
        with closing(self.connect()) as connection:
            units = connection.execute(
                f"""
                SELECT e.catalogue_id, e.category, e.election_date,
                       e.source_file, e.result_type, e.round,
                       e.municipality, e.region, e.province,
                       COALESCE(e.college, '') AS college,
                       COALESCE(e.constituency, '') AS constituency,
                       MAX(e.electors) AS electors,
                       MAX(e.voters) AS voters,
                       SUM(e.votes) AS result_votes
                FROM election_results e
                WHERE (
                    e.municipality_key = ?
                    OR e.municipality_key LIKE ?
                    OR e.municipality_key IN ({legacy_placeholders})
                )
                  AND e.category IN ({placeholders})
                GROUP BY e.catalogue_id, e.category, e.election_date,
                         e.source_file, e.result_type, e.round,
                         e.municipality, e.region, e.province,
                         COALESCE(e.college, ''),
                         COALESCE(e.constituency, '')
                ORDER BY e.election_date, e.category, e.source_file,
                         e.result_type, college
                """,
                (
                    municipality_key,
                    f"{municipality_key}_%",
                    *legacy_keys,
                    *reference_categories,
                ),
            ).fetchall()

        layers: dict[tuple[Any, ...], dict[str, Any]] = {}
        for unit in units:
            canonical = corrected_municipality(
                unit["municipality"],
                category=unit["category"],
                year=int(unit["election_date"][:4]),
                geography=unit["constituency"] or unit["region"],
                college_label=unit["college"] or None,
            )
            if slug(canonical or "") != municipality_key:
                continue
            if not geography_matches(
                unit, province=province, region=region, constituency=constituency
            ):
                continue
            key = (
                unit["catalogue_id"],
                unit["category"],
                unit["election_date"],
                unit["source_file"],
                unit["result_type"],
                unit["round"],
            )
            layer = layers.setdefault(
                key,
                {
                    "tipo_elezione": unit["category"],
                    "data": unit["election_date"],
                    "comune": municipality,
                    "fonte_file": unit["source_file"],
                    "tipo_risultato": unit["result_type"],
                    "turno": unit["round"],
                    "parti_rilevate": 0,
                    "aventi_diritto": 0,
                    "votanti": 0,
                    "voti_risultato": 0,
                    "_complete_electors": True,
                    "_complete_voters": True,
                },
            )
            layer["parti_rilevate"] += 1
            if unit["electors"] is None:
                layer["_complete_electors"] = False
            else:
                layer["aventi_diritto"] += int(unit["electors"])
            if unit["voters"] is None:
                layer["_complete_voters"] = False
            else:
                layer["votanti"] += int(unit["voters"])
            layer["voti_risultato"] += int(unit["result_votes"] or 0)

        by_election: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for layer in layers.values():
            if not layer.pop("_complete_electors"):
                layer["aventi_diritto"] = None
            if not layer.pop("_complete_voters"):
                layer["votanti"] = None
            by_election.setdefault(
                (layer["tipo_elezione"], layer["data"]), []
            ).append(layer)

        selected: list[dict[str, Any]] = []
        for candidates in by_election.values():
            selected.append(
                max(
                    candidates,
                    key=lambda row: (
                        not is_preference_file(row["fonte_file"]),
                        row["aventi_diritto"] is not None,
                        row["tipo_risultato"] == "list",
                        row["votanti"] is not None,
                        row["voti_risultato"],
                    ),
                )
            )

        official = self.official_municipality_verifications(
            municipality=municipality,
            categories=reference_categories,
            province=province,
            region=region,
            constituency=constituency,
        )
        for row in selected:
            verification = official.get(
                (row["tipo_elezione"], row["data"])
            )
            row.update(
                {
                    "fonte_aggregazione": "open_data",
                    "aventi_diritto_open_data": None,
                    "votanti_open_data": None,
                    "voti_risultato_open_data": None,
                    "verifica_ufficiale_stato": (
                        verification["stato"] if verification else None
                    ),
                    "verifica_ufficiale_pagine": (
                        verification["pagine"] if verification else 0
                    ),
                    "verifica_ufficiale_fonti": (
                        verification["fonti"] if verification else []
                    ),
                    "verifica_ufficiale_data": (
                        verification["verificato_il"] if verification else None
                    ),
                }
            )
            if verification and verification["insieme_completo"]:
                row["fonte_aggregazione"] = "official_municipality_pages"
                row["aventi_diritto_open_data"] = row["aventi_diritto"]
                row["votanti_open_data"] = row["votanti"]
                row["voti_risultato_open_data"] = row["voti_risultato"]
                if verification["aventi_diritto"] is not None:
                    row["aventi_diritto"] = verification["aventi_diritto"]
                if verification["votanti"] is not None:
                    row["votanti"] = verification["votanti"]
                if verification["voti_validi"] is not None:
                    row["voti_risultato"] = verification["voti_validi"]

        dated = sorted(
            [(date.fromisoformat(row["data"]), row) for row in selected],
            key=lambda item: (item[0], item[1]["tipo_elezione"]),
        )
        for current_date, row in dated:
            electors = row["aventi_diritto"]
            voters = row["votanti"]
            votes = row["voti_risultato"]
            vote_ratio = (
                round(votes / electors, 6) if electors not in (None, 0) else None
            )
            same_date_elector_references = [
                (other_date, other)
                for other_date, other in dated
                if other is not row
                and other_date == current_date
                and other["tipo_elezione"] != row["tipo_elezione"]
                and other["aventi_diritto"] not in (None, 0)
            ]
            adjacent_elector_references = [
                (other_date, other)
                for other_date, other in dated
                if other is not row
                and other["tipo_elezione"] == row["tipo_elezione"]
                and other["aventi_diritto"] not in (None, 0)
            ]
            reference_date = None
            reference_category = None
            reference_method = None
            reference_electors = None
            reference_ratio = None
            if same_date_elector_references:
                reference_date, reference = same_date_elector_references[0]
                reference_category = reference["tipo_elezione"]
                reference_method = "same_date_other_chamber"
            elif adjacent_elector_references:
                reference_date, reference = min(
                    adjacent_elector_references,
                    key=lambda item: abs((item[0] - current_date).days),
                )
                reference_category = reference["tipo_elezione"]
                reference_method = "adjacent_same_chamber"
            else:
                reference = None
            if reference is not None:
                reference_electors = int(reference["aventi_diritto"])
                if electors is not None:
                    reference_ratio = round(electors / reference_electors, 6)

            same_date_voter_references = [
                (other_date, other)
                for other_date, other in dated
                if other is not row
                and other_date == current_date
                and other["tipo_elezione"] != row["tipo_elezione"]
                and other["votanti"] not in (None, 0)
            ]
            adjacent_voter_references = [
                (other_date, other)
                for other_date, other in dated
                if other is not row
                and other["tipo_elezione"] == row["tipo_elezione"]
                and other["votanti"] not in (None, 0)
            ]
            same_date_category = None
            same_date_voters = None
            same_date_voter_ratio = None
            if same_date_voter_references:
                _, same_date_row = same_date_voter_references[0]
                same_date_category = same_date_row["tipo_elezione"]
                same_date_voters = int(same_date_row["votanti"])
                if voters not in (None, 0):
                    same_date_voter_ratio = round(voters / same_date_voters, 6)
                comparison_method = "same_date_other_chamber"
                previous_date = previous_row = next_date = next_row = None
            else:
                previous = [
                    item for item in adjacent_voter_references
                    if item[0] < current_date
                ]
                following = [
                    item for item in adjacent_voter_references
                    if item[0] > current_date
                ]
                previous_date, previous_row = max(previous, default=(None, None))
                next_date, next_row = min(following, default=(None, None))
                comparison_method = (
                    "adjacent_same_chamber"
                    if previous_row is not None or next_row is not None
                    else None
                )
            previous_voters = (
                int(previous_row["votanti"]) if previous_row is not None else None
            )
            next_voters = int(next_row["votanti"]) if next_row is not None else None
            previous_voter_ratio = (
                round(voters / previous_voters, 6)
                if voters not in (None, 0) and previous_voters not in (None, 0)
                else None
            )
            next_voter_ratio = (
                round(voters / next_voters, 6)
                if voters not in (None, 0) and next_voters not in (None, 0)
                else None
            )
            voter_ratios = (
                [same_date_voter_ratio]
                if same_date_voter_ratio is not None
                else [
                    ratio
                    for ratio in (previous_voter_ratio, next_voter_ratio)
                    if ratio is not None
                ]
            )
            voters_comparable = (
                all(
                    1 - voter_tolerance <= ratio <= 1 + voter_tolerance
                    for ratio in voter_ratios
                )
                if voter_ratios
                else None
            )

            votes_exceed_electors = (
                electors not in (None, 0) and votes > electors * 1.02
            )
            voters_exceed_electors = (
                electors not in (None, 0)
                and voters is not None
                and voters > electors * 1.01
            )
            votes_exceed_voters = voters is not None and votes > voters * 1.02
            if (
                votes_exceed_electors
                or voters_exceed_electors
                or votes_exceed_voters
            ):
                status = "invalid"
            elif electors in (None, 0) or voters in (None, 0) or not voter_ratios:
                status = "insufficient_data"
            elif (
                vote_ratio is None
                or not 0.2 <= vote_ratio <= 1.02
                or (
                    reference_ratio is not None
                    and not 0.65 <= reference_ratio <= 1.35
                )
                or voters_comparable is False
            ):
                status = "warning"
            else:
                status = "pass"

            map_version = district_map_for(row["tipo_elezione"], current_date.year)
            source_ids = list(map_version.source_ids) if map_version else []
            row.update(
                {
                    "rapporto_voti_aventi_diritto": vote_ratio,
                    "data_riferimento": (
                        reference_date.isoformat() if reference_date else None
                    ),
                    "tipo_elezione_riferimento": reference_category,
                    "metodo_riferimento": reference_method,
                    "aventi_diritto_riferimento": reference_electors,
                    "rapporto_aventi_diritto_riferimento": reference_ratio,
                    "metodo_confronto_votanti": comparison_method,
                    "tipo_elezione_stessa_data": same_date_category,
                    "votanti_stessa_data": same_date_voters,
                    "rapporto_votanti_stessa_data": same_date_voter_ratio,
                    "data_precedente": (
                        previous_date.isoformat() if previous_date else None
                    ),
                    "votanti_precedenti": previous_voters,
                    "rapporto_votanti_precedenti": previous_voter_ratio,
                    "data_successiva": next_date.isoformat() if next_date else None,
                    "votanti_successivi": next_voters,
                    "rapporto_votanti_successivi": next_voter_ratio,
                    "tolleranza_votanti": voter_tolerance,
                    "votanti_comparabili": voters_comparable,
                    "mappa_collegi_versione": map_version.id if map_version else None,
                    "fonti_confini_ids": source_ids,
                    "fonti_confini_urls": [
                        LAW_BY_ID[source_id].source_url for source_id in source_ids
                    ],
                    "fonte_confini_id": boundary_source(
                        row["tipo_elezione"], current_date.year
                    ),
                    "stato": status,
                }
            )
        return sorted(
            (
                row
                for row in selected
                if row["tipo_elezione"] in requested_categories
            ),
            key=lambda row: (row["data"], row["tipo_elezione"]),
        )

    def municipality_election_layer(
        self,
        *,
        municipality: str,
        category: str,
        election_date: date,
        province: str | None = None,
        region: str | None = None,
        constituency: str | None = None,
    ) -> dict[str, Any] | None:
        """Return one local election layer without rebuilding adjacent history."""
        municipality_key = slug(canonical_municipality(municipality) or municipality)
        legacy_keys = municipality_key_variants(municipality) + corrected_label_keys(
            municipality, category=category, year=election_date.year
        )
        legacy_placeholders = ",".join("?" for _ in legacy_keys)
        with closing(self.connect()) as connection:
            units = connection.execute(
                f"""SELECT e.catalogue_id, e.source_file, e.result_type,
                           e.round, e.municipality, e.region, e.province,
                           COALESCE(e.college, '') AS college,
                           COALESCE(e.constituency, '') AS constituency,
                           MAX(e.electors) AS electors,
                           MAX(e.voters) AS voters,
                           SUM(e.votes) AS result_votes
                      FROM election_results e
                     WHERE e.category=? AND e.election_date=?
                       AND (
                           e.municipality_key = ?
                           OR e.municipality_key LIKE ?
                           OR e.municipality_key IN ({legacy_placeholders})
                       )
                          GROUP BY e.catalogue_id, e.source_file, e.result_type,
                              e.round, e.municipality, e.region, e.province,
                              COALESCE(e.college, ''),
                              COALESCE(e.constituency, '')
                     ORDER BY e.source_file, e.result_type, e.round, college""",
                (
                    category,
                    election_date.isoformat(),
                    municipality_key,
                    f"{municipality_key}_%",
                    *legacy_keys,
                ),
            ).fetchall()

        layers: dict[tuple[Any, ...], dict[str, Any]] = {}
        for unit in units:
            canonical = corrected_municipality(
                unit["municipality"],
                category=category,
                year=election_date.year,
                geography=unit["constituency"] or unit["region"],
                college_label=unit["college"] or None,
            )
            if slug(canonical or "") != municipality_key:
                continue
            if not geography_matches(
                unit, province=province, region=region, constituency=constituency
            ):
                continue
            key = (
                unit["catalogue_id"],
                unit["source_file"],
                unit["result_type"],
                unit["round"],
            )
            layer = layers.setdefault(
                key,
                {
                    "tipo_elezione": category,
                    "data": election_date.isoformat(),
                    "comune": municipality,
                    "fonte_file": unit["source_file"],
                    "tipo_risultato": unit["result_type"],
                    "turno": unit["round"],
                    "parti_rilevate": 0,
                    "aventi_diritto": 0,
                    "votanti": 0,
                    "voti_risultato": 0,
                    "_complete_electors": True,
                    "_complete_voters": True,
                },
            )
            layer["parti_rilevate"] += 1
            if unit["electors"] is None:
                layer["_complete_electors"] = False
            else:
                layer["aventi_diritto"] += int(unit["electors"])
            if unit["voters"] is None:
                layer["_complete_voters"] = False
            else:
                layer["votanti"] += int(unit["voters"])
            layer["voti_risultato"] += int(unit["result_votes"] or 0)

        candidates = []
        for layer in layers.values():
            if not layer.pop("_complete_electors"):
                layer["aventi_diritto"] = None
            if not layer.pop("_complete_voters"):
                layer["votanti"] = None
            candidates.append(layer)
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda row: (
                not is_preference_file(row["fonte_file"]),
                row["turno"] == 1,
                row["turno"] is None,
                row["aventi_diritto"] is not None,
                row["tipo_risultato"] == "list",
                row["votanti"] is not None,
                row["voti_risultato"],
            ),
        )

    def municipality_party_totals(
        self,
        *,
        municipality: str,
        category: str,
        election_date: date,
        source_file: str,
        result_type: str,
        round_number: int | None = None,
        province: str | None = None,
        region: str | None = None,
        constituency: str | None = None,
    ) -> list[dict[str, Any]]:
        """Aggregate one selected result layer across municipality fragments."""
        municipality_key = slug(canonical_municipality(municipality) or municipality)
        legacy_keys = municipality_key_variants(municipality) + corrected_label_keys(
            municipality, category=category, year=election_date.year
        )
        legacy_placeholders = ",".join("?" for _ in legacy_keys)
        round_clause = ""
        round_parameters: list[int] = []
        if round_number is not None:
            round_clause = "AND round = ?"
            round_parameters.append(round_number)
        with closing(self.connect()) as connection:
            rows = connection.execute(
                f"""
                SELECT municipality, region, province, constituency, college,
                       subject, subject_key, votes
                FROM election_results
                WHERE (
                    municipality_key = ?
                    OR municipality_key LIKE ?
                    OR municipality_key IN ({legacy_placeholders})
                )
                  AND category = ?
                  AND election_date = ?
                  AND source_file = ?
                  AND result_type = ?
                  {round_clause}
                ORDER BY subject, municipality
                """,
                (
                    municipality_key,
                    f"{municipality_key}_%",
                    *legacy_keys,
                    category,
                    election_date.isoformat(),
                    source_file,
                    result_type,
                    *round_parameters,
                ),
            ).fetchall()

        totals: dict[str, dict[str, Any]] = {}
        for row in rows:
            canonical = corrected_municipality(
                row["municipality"],
                category=category,
                year=election_date.year,
                geography=row["constituency"] or row["region"],
                college_label=row["college"],
            )
            if slug(canonical or "") != municipality_key:
                continue
            if not geography_matches(
                row, province=province, region=region, constituency=constituency
            ):
                continue
            key = row["subject_key"] or slug(row["subject"])
            total = totals.setdefault(
                key,
                {
                    "subject_key": key,
                    "subject": row["subject"],
                    "votes": 0,
                    "parts": 0,
                },
            )
            total["votes"] += int(row["votes"] or 0)
            total["parts"] += 1
        return sorted(totals.values(), key=lambda row: row["subject_key"])

    @staticmethod
    def _party_filters(
        *,
        year: int | None,
        election_date: date | None,
        municipality: str | None,
        province: str | None,
        party: str | None,
        round_number: int | None,
    ) -> tuple[str, list[Any]]:
        clauses = ["c.category = 'comunali'"]
        parameters: list[Any] = []
        if year is not None:
            clauses.append("substr(p.election_date, 1, 4) = ?")
            parameters.append(str(year))
        if election_date is not None:
            clauses.append("p.election_date = ?")
            parameters.append(election_date.isoformat())
        if municipality:
            clauses.append("p.municipality_key = ?")
            parameters.append(slug(municipality))
        if province:
            clauses.append("p.province = ? COLLATE NOCASE")
            parameters.append(province)
        if party:
            clauses.append("p.party_key = ?")
            parameters.append(slug(party))
        if round_number == 1:
            clauses.append("(p.round = 1 OR p.round IS NULL)")
        elif round_number is not None:
            clauses.append("p.round = ?")
            parameters.append(round_number)
        return " AND ".join(clauses), parameters

    @staticmethod
    def _party_row(record: sqlite3.Row) -> dict[str, Any]:
        return {
            "data": record["election_date"],
            "regione": record["region"],
            "provincia": record["province"],
            "comune": record["municipality"],
            "partito": record["party"],
            "voti": record["votes"],
            "turno": record["round"],
            "candidato": record["candidate"],
            "seggi": record["seats"],
            "fonte_file": record["source_file"],
            "fonte_riga": record["source_row"],
        }

    def query_party_results(
        self,
        *,
        year: int | None,
        election_date: date | None,
        municipality: str | None,
        province: str | None,
        party: str | None,
        round_number: int | None,
        limit: int,
        offset: int,
    ) -> tuple[int, list[dict[str, Any]]]:
        where, parameters = self._party_filters(
            year=year,
            election_date=election_date,
            municipality=municipality,
            province=province,
            party=party,
            round_number=round_number,
        )
        with closing(self.connect()) as connection:
            count = int(
                connection.execute(
                    f"""
                    SELECT COUNT(*) AS n FROM party_results p
                    JOIN catalogues c ON c.id = p.catalogue_id
                    WHERE {where}
                    """,
                    parameters,
                ).fetchone()["n"]
            )
            selected = connection.execute(
                f"""
                SELECT p.* FROM party_results p
                JOIN catalogues c ON c.id = p.catalogue_id
                WHERE {where}
                ORDER BY p.election_date, p.region, p.province, p.municipality,
                         p.party, p.candidate, p.source_row
                LIMIT ? OFFSET ?
                """,
                [*parameters, limit, offset],
            ).fetchall()
        return count, [self._party_row(record) for record in selected]

    def iter_party_results(
        self,
        *,
        year: int | None,
        election_date: date | None,
        municipality: str | None,
        province: str | None,
        party: str | None,
        round_number: int | None,
    ):
        where, parameters = self._party_filters(
            year=year,
            election_date=election_date,
            municipality=municipality,
            province=province,
            party=party,
            round_number=round_number,
        )
        connection = self.connect()
        try:
            cursor = connection.execute(
                f"""
                SELECT p.* FROM party_results p
                JOIN catalogues c ON c.id = p.catalogue_id
                WHERE {where}
                ORDER BY p.election_date, p.region, p.province, p.municipality,
                         p.party, p.candidate, p.source_row
                """,
                parameters,
            )
            for record in cursor:
                yield self._party_row(record)
        finally:
            connection.close()

    def query_archive(
        self,
        *,
        category: str,
        election_date: date,
        municipality: str | None,
        province: str | None,
        limit: int,
        offset: int,
    ) -> tuple[int, list[dict[str, Any]]]:
        clauses = ["c.category = ?", "c.election_date = ?"]
        parameters: list[Any] = [category, election_date.isoformat()]
        if municipality:
            clauses.append("r.municipality_key = ?")
            parameters.append(slug(municipality))
        if province:
            clauses.append("r.province = ? COLLATE NOCASE")
            parameters.append(province)
        where = " AND ".join(clauses)
        with closing(self.connect()) as connection:
            count = int(
                connection.execute(
                    f"""
                    SELECT COUNT(*) AS n FROM archive_rows r
                    JOIN catalogues c ON c.id = r.catalogue_id
                    WHERE {where}
                    """,
                    parameters,
                ).fetchone()["n"]
            )
            selected = connection.execute(
                f"""
                SELECT c.category, c.election_date, r.file_name, r.row_number,
                       r.payload_json
                FROM archive_rows r
                JOIN catalogues c ON c.id = r.catalogue_id
                WHERE {where}
                ORDER BY r.file_name, r.row_number
                LIMIT ? OFFSET ?
                """,
                [*parameters, limit, offset],
            ).fetchall()
        rows = []
        for record in selected:
            payload = json.loads(record["payload_json"])
            payload["_meta"] = {
                "category": record["category"],
                "election_date": record["election_date"],
                "file_name": record["file_name"],
                "row_number": record["row_number"],
            }
            rows.append(payload)
        return count, rows

    def list_municipalities(
        self, *, category: str, election_date: date
    ) -> list[dict[str, Any]]:
        with closing(self.connect()) as connection:
            selected = connection.execute(
                """
                SELECT r.municipality AS comune,
                       MAX(r.province) AS provincia,
                       MAX(r.region) AS regione,
                       COUNT(*) AS rows
                FROM archive_rows r
                JOIN catalogues c ON c.id = r.catalogue_id
                WHERE c.category = ? AND c.election_date = ?
                  AND r.municipality IS NOT NULL
                GROUP BY r.municipality_key, r.municipality
                ORDER BY r.municipality COLLATE NOCASE
                """,
                (category, election_date.isoformat()),
            ).fetchall()
        return [dict(row) for row in selected]


class ReadOnlyDatabase(Database):
    """An existing database opened read-only, without schema migrations."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection
