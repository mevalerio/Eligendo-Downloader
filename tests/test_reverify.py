import importlib.util
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from app.database import Database
from app.schemas import ElectionInfo, Geography, PageResult, ResultRecord

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("reverify", ROOT / "scripts" / "reverify_from_snapshots.py")
reverify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reverify)

from tests.test_history import entry, source_row  # noqa: E402


def _page(url, label, college, electors, parties):
    return PageResult(
        source_url=url,
        retrieved_at=datetime.now(timezone.utc),
        election=ElectionInfo(code="E", name="Europee", date=date(1994, 6, 12)),
        geography=Geography(regione="LAZIO", provincia="ROMA", comune=label, query_codes={"lev2": college}),
        summary={"elettori": electors, "votanti": electors},
        records=[ResultRecord(record_type="list", name=name, votes=votes) for name, votes in parties]
        + [ResultRecord(record_type="total", name="TOTALI", votes=sum(v for _, v in parties))],
    )


def test_reverify_applies_current_rules_and_writes_only_when_asked(tmp_path, monkeypatch) -> None:
    path = tmp_path / "reverify.sqlite3"
    database = Database(path)
    database.replace_archive(
        entry("europee", date(1994, 6, 12), "europee-19940612.zip"),
        sha256="e",
        rows=[
            source_row({"lista": party, "voti_lista": str(votes), "elettori": "100", "votanti": "100"},
                       row_number=2 + index, region="LAZIO", province="ROMA", municipality="ROMA")
            for index, (party, votes) in enumerate((("FED.DEI VERDI", 40), ("PDS", 60)))
        ],
    )
    page = _page("https://elezionistorico.interno.gov.it/index.php?tpel=E&roma", "ROMA", "1", 100,
                 (("FEDERAZIONE DEI VERDI", 40), ("PDS", 60)))
    database.store_snapshot(page)
    # The result stored by an earlier run, before abbreviations were paired.
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO official_municipality_verifications(category, election_date, municipality,
                   municipality_key, verified_at, status, complete_set, official_pages, source_urls_json, payload_json)
               VALUES ('europee', '1994-06-12', 'ROMA', 'p:roma|roma', 'x', 'mismatch', 1, 1, ?, '{}')""",
            (json.dumps([page.source_url]),),
        )
        connection.commit()

    groups = reverify.grouped_pages(database, "europee", date(1994, 6, 12))
    assert list(groups) == ["p:roma|roma"]

    for extra in ([], ["--write"]):
        monkeypatch.setattr(sys, "argv", ["reverify", "--database", str(path), "--only-flagged", *extra])
        reverify.main()
        with database.connect() as connection:
            status = connection.execute(
                "SELECT status FROM official_municipality_verifications WHERE municipality_key='p:roma|roma'"
            ).fetchone()[0]
        assert status == ("mismatch" if not extra else "exact_match")
