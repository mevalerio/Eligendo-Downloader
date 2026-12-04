import csv
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.archive import ArchiveRow
from app.config import Settings
from app.database import Database
from app.history import normalise_history_results
from app.schemas import CatalogueEntry, ElectionInfo, Geography, PageResult, ResultRecord
from app.service import EligendoService
from app.utils import slug


def source_row(
    payload: dict,
    *,
    file_name: str = "results.csv",
    row_number: int = 2,
    region: str | None = "LAZIO",
    province: str | None = "ROMA",
    municipality: str | None = "ROMA",
    circoscrizione: str | None = None,
) -> ArchiveRow:
    return ArchiveRow(
        file_name=file_name,
        row_number=row_number,
        region=region,
        circoscrizione=circoscrizione,
        province=province,
        municipality=municipality,
        municipality_key=slug(municipality) if municipality else None,
        payload=payload,
    )


def entry(category: str, election_date: date, filename: str) -> CatalogueEntry:
    return CatalogueEntry(
        category=category,
        year=election_date.year,
        relative_path=f"{category}/{filename}",
        filename=filename,
        election_date=election_date,
        identifier=election_date.strftime("%Y%m%d"),
        download_url=(
            f"https://dait.interno.gov.it/documenti/opendata/"
            f"{category}/{filename}"
        ),
    )


def test_history_normaliser_joins_summary_and_excludes_sections() -> None:
    election_date = date(2026, 6, 7)
    rows = [
        source_row(
            {
                "turno": "1",
                "elettoritot": "1000",
                "numvotantitotali": "600",
                "skbianche": "10",
            },
            file_name="_OPENDATA_Scrutini_LivComune.txt",
        ),
        source_row(
            {
                "turno": "1",
                "descrlista": "LISTA ROMA",
                "votilista": "450",
                "seggilista": "5",
                "cognome": "ROSSI",
                "nome": "ANNA",
            },
            file_name="_OPENDATA_Liste&Cand_LivComune.txt",
            row_number=3,
        ),
        source_row(
            {
                "sezione": "SEZIONE 1",
                "turno": "1",
                "descrlista": "LISTA ROMA",
                "votilista": "120",
            },
            file_name="_OPENDATA_Liste&Cand_LivSezione.txt",
            row_number=4,
        ),
    ]

    results = normalise_history_results(
        rows,
        category="comunali",
        election_date=election_date,
    )

    assert len(results) == 1
    result = results[0]
    assert result.party == "LISTA ROMA"
    assert result.votes == 450
    assert result.candidate == "ROSSI ANNA"
    assert result.electors == 1000
    assert result.voters == 600
    assert result.turnout_percentage == 60.0
    assert result.blank_ballots == 10


def test_history_normaliser_expands_referendum_options() -> None:
    results = normalise_history_results(
        [
            source_row(
                {
                    "num_referendum": "2",
                    "quesito": "Example question",
                    "elettori": "100",
                    "votanti": "80",
                    "voti_si": "45",
                    "voti_no": "30",
                    "schede_bianche": "5",
                }
            )
        ],
        category="referendum",
        election_date=date(2022, 6, 12),
    )

    assert [(result.option, result.votes) for result in results] == [
        ("SI", 45),
        ("NO", 30),
    ]
    assert all(result.question_number == "2" for result in results)
    assert all(result.valid_votes == 75 for result in results)


def test_history_normaliser_accepts_italian_decimal_integers() -> None:
    results = normalise_history_results(
        [
            source_row(
                {
                    "lista": "LISTA REGIONALE",
                    "voti_lista": "1.234,00",
                    "elettori": "2.000,00",
                    "votanti": "1.500,00",
                }
            )
        ],
        category="regionali",
        election_date=date(2018, 3, 4),
    )

    assert len(results) == 1
    assert results[0].votes == 1234
    assert results[0].electors == 2000
    assert results[0].voters == 1500


def test_history_normaliser_preserves_full_college_field_names() -> None:
    results = normalise_history_results(
        [
            source_row(
                {
                    "collegioplurinominale": "LAZIO 1 - 01",
                    "collegiouninominale": "01 - ROMA - TRIONFALE",
                    "lista": "LISTA A",
                    "voti_lista": "60",
                    "elettori": "100",
                    "votanti": "80",
                }
            )
        ],
        category="camera",
        election_date=date(2018, 3, 4),
    )

    assert results[0].college == "01 - ROMA - TRIONFALE"


def test_history_normaliser_preserves_short_college_field() -> None:
    results = normalise_history_results(
        [
            source_row(
                {
                    "coll": "Brescia - Flero",
                    "lista": "LISTA A",
                    "voti_lista": "60",
                    "elettori": "100",
                    "votanti": "80",
                }
            )
        ],
        category="camera",
        election_date=date(2001, 5, 13),
    )

    assert results[0].college == "Brescia - Flero"


def test_history_normaliser_accepts_2024_european_columns() -> None:
    row = source_row(
        {
            "desclista": "PARTITO EUROPEO",
            "numvoti": "321",
            "elettori": "1000",
            "votanti": "600",
            "numschedebianche": "5",
            "numschedecontestat": "2",
        }
    )
    results = normalise_history_results(
        [row],
        category="europee",
        election_date=date(2024, 6, 9),
    )

    assert len(results) == 1
    assert results[0].party == "PARTITO EUROPEO"
    assert results[0].votes == 321
    assert results[0].blank_ballots == 5
    assert results[0].contested_ballots == 2


def test_history_normaliser_aggregates_section_only_archives() -> None:
    rows = [
        source_row(
            {
                "sezione": section,
                "elettori_totali": electors,
                "votanti_totali": voters,
                "schede_bianche": blank,
                "lista": party,
                "voti_lista": votes,
            },
            file_name="risultati_regionali.csv",
            row_number=row_number,
        )
        for section, electors, voters, blank, party, votes, row_number in (
            ("1", "100", "70", "2", "LISTA A", "40", 2),
            ("2", "120", "80", "1", "LISTA A", "50", 3),
            ("1", "100", "70", "2", "LISTA B", "20", 4),
            ("2", "120", "80", "1", "LISTA B", "20", 5),
        )
    ]
    results = normalise_history_results(
        rows,
        category="regionali",
        election_date=date(2024, 11, 17),
    )

    assert [(result.party, result.votes) for result in results] == [
        ("LISTA A", 90),
        ("LISTA B", 40),
    ]
    assert all(result.electors == 220 for result in results)
    assert all(result.voters == 150 for result in results)
    assert all(result.blank_ballots == 3 for result in results)
    assert all(result.source_row == 0 for result in results)


def test_history_normaliser_derives_2025_referendum_no_votes() -> None:
    results = normalise_history_results(
        [
            source_row(
                {
                    "numquesito": "1",
                    "quesitoreferendum": "Example question",
                    "elettoritot": "100",
                    "votantitot": "80",
                    "votivalidi": "75",
                    "votivalidi_si": "45",
                }
            )
        ],
        category="referendum",
        election_date=date(2025, 6, 8),
    )

    assert [(result.option, result.votes) for result in results] == [
        ("SI", 45),
        ("NO", 30),
    ]
    assert all(result.question == "Example question" for result in results)


def test_history_api_and_rome_lazio_coverage(tmp_path, monkeypatch) -> None:
    database = Database(tmp_path / "history.sqlite3")
    assembly_date = date(1946, 6, 2)
    referendum_date = date(1995, 6, 11)
    municipal_date = date(2024, 6, 9)

    database.replace_archive(
        entry(
            "assemblea_costituente",
            assembly_date,
            "assemblea_costituente-19460602.zip",
        ),
        sha256="assembly",
        rows=[
            source_row(
                {
                    "lista": "DC",
                    "voti_lista": "218383",
                    "elettori": "970156",
                    "votanti": "783865",
                },
                region=None,
            )
        ],
    )
    database.replace_archive(
        entry("referendum", referendum_date, "referendum-19950611.zip"),
        sha256="referendum",
        rows=[
            source_row(
                {
                    "num_referendum": "1",
                    "numvotisi": "10",
                    "numvotino": "20",
                },
                municipality=None,
            )
        ],
    )
    database.replace_archive(
        entry("comunali", municipal_date, "comunali-20240609.zip"),
        sha256="municipal",
        rows=[
            source_row(
                {"lista": "LISTA CIVICA", "voti": "100"},
                province="VITERBO",
                municipality="VITERBO",
            )
        ],
    )

    monkeypatch.setattr(main, "database", database)
    client = TestClient(main.app)

    response = client.get(
        "/api/v1/history/results",
        params={"comune": "ROMA", "category": "assemblea_costituente"},
    )
    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert response.json()["rows"][0]["partito"] == "DC"

    csv_response = client.get(
        "/api/v1/history/results.csv",
        params={"comune": "ROMA"},
    )
    assert csv_response.status_code == 200
    assert "TIPO_ELEZIONE;DATA;TURNO;REGIONE" in csv_response.text
    assert ";ROMA;" in csv_response.text

    coverage_response = client.get(
        "/api/v1/history/coverage/municipality",
        params={"regione": "LAZIO", "comune": "ROMA"},
    )
    assert coverage_response.status_code == 200
    coverage = coverage_response.json()
    assert coverage["elections_checked"] == 3
    assert coverage["present"] == 1
    assert coverage["missing"] == 1
    assert coverage["not_available_at_municipality_level"] == 1


def test_main_results_disambiguate_homonymous_municipalities(
    tmp_path, monkeypatch
) -> None:
    database = Database(tmp_path / "homonyms.sqlite3")
    database.replace_archive(
        entry("camera", date(1958, 5, 25), "camera-19580525.zip"),
        sha256="homonyms",
        rows=[
            source_row(
                {"lista": "DC", "voti_lista": "100"},
                municipality="BRIONE",
                province="BRESCIA",
                region="LOMBARDIA",
                row_number=2,
            ),
            source_row(
                {"lista": "DC", "voti_lista": "200"},
                municipality="BRIONE",
                province="TRENTO",
                region="TRENTINO-ALTO ADIGE",
                row_number=3,
            ),
            source_row(
                {"lista": "DC", "voti_lista": "300"},
                municipality="CALLIANO",
                province=None,
                region="TRENTINO-ALTO ADIGE",
                row_number=4,
            ),
        ],
    )
    monkeypatch.setattr(main, "database", database)
    client = TestClient(main.app)

    response = client.get(
        "/api/v1/history/results",
        params={"category": "camera", "comune": "BRIONE"},
    )
    assert response.status_code == 200
    rows = response.json()["rows"]
    assert response.json()["count"] == 2
    assert {row["provincia"] for row in rows} == {"BRESCIA", "TRENTO"}
    assert {row["chiave_comune_tornata"] for row in rows} == {
        "1958-05-25|brescia|brione",
        "1958-05-25|trento|brione",
    }
    assert {row["stato_localizzazione"] for row in rows} == {
        "region_province_municipality"
    }

    csv_response = client.get(
        "/api/v1/history/results.csv",
        params={"category": "camera", "comune": "BRIONE"},
    )
    assert csv_response.status_code == 200
    assert "REGIONE;CIRCOSCRIZIONE;PROVINCIA;COMUNE;CHIAVE_COMUNE_TORNATA;STATO_LOCALIZZAZIONE" in csv_response.text
    assert "1958-05-25|brescia|brione" in csv_response.text
    assert "1958-05-25|trento|brione" in csv_response.text

    incomplete = client.get(
        "/api/v1/history/results",
        params={"category": "camera", "comune": "CALLIANO"},
    ).json()["rows"][0]
    assert incomplete["chiave_comune_tornata"] is None
    assert incomplete["stato_localizzazione"] == "region_municipality_incomplete"


def test_national_geography_table_groups_units_and_streams_csv(
    tmp_path, monkeypatch
) -> None:
    database = Database(tmp_path / "geography.sqlite3")
    database.replace_archive(
        entry("camera", date(1994, 3, 27), "camera-19940327.zip"),
        sha256="camera",
        rows=[
            source_row(
                {
                    "lista": "LISTA A",
                    "voti_lista": "40",
                    "elettori": "100",
                    "votanti": "80",
                    "voti_validi": "50",
                    "collegio": "ROMA 1",
                },
                row_number=2,
            ),
            source_row(
                {
                    "lista": "LISTA B",
                    "voti_lista": "10",
                    "elettori": "100",
                    "votanti": "80",
                    "voti_validi": "50",
                    "collegio": "ROMA 1",
                },
                file_name="candidate-results.csv",
                row_number=3,
            ),
            source_row(
                {
                    "lista": "LISTA A",
                    "voti_lista": "30",
                    "elettori": "70",
                    "votanti": "55",
                    "voti_validi": "60",
                },
                row_number=4,
                province="VITERBO",
                municipality="VITERBO",
            ),
            source_row(
                {
                    "lista": "LISTA A",
                    "voti_lista": "25",
                    "elettori": "60",
                    "votanti": "45",
                    "voti_validi": "50",
                },
                row_number=5,
                region="LOMBARDIA",
                province="MILANO",
                municipality="MILANO",
            ),
        ],
    )
    monkeypatch.setattr(main, "database", database)
    client = TestClient(main.app)

    response = client.get(
        "/api/v1/history/coverage/national",
        params={"category": "camera", "year": 1994},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 3
    assert {row["comune"] for row in payload["rows"]} == {
        "ROMA",
        "VITERBO",
        "MILANO",
    }
    roma = next(row for row in payload["rows"] if row["comune"] == "ROMA")
    assert roma["regione"] == "LAZIO"
    assert roma["collegio"] == "ROMA 1"
    assert roma["righe"] == 2
    assert roma["soggetti"] == 2
    assert roma["file_count"] == 2

    csv_response = client.get(
        "/api/v1/history/coverage/national.csv",
        params={"category": "camera", "comune": "ROMA"},
    )
    assert csv_response.status_code == 200
    assert "TIPO_ELEZIONE;DATA;LIVELLO;REGIONE" in csv_response.text
    assert ";LAZIO;;ROMA;" in csv_response.text


def test_municipality_audit_reconstructs_split_colleges(
    tmp_path, monkeypatch
) -> None:
    database = Database(tmp_path / "audit.sqlite3")
    database.replace_archive(
        entry("camera", date(1992, 4, 5), "camera-19920405.zip"),
        sha256="reference",
        rows=[
            source_row(
                {
                    "lista": "LISTA A",
                    "voti_lista": "500",
                    "elettori": "1000",
                    "votanti": "800",
                }
            )
        ],
    )
    database.replace_archive(
        entry("camera", date(1994, 3, 27), "camera-19940327.zip"),
        sha256="split",
        rows=[
            source_row(
                {
                    "collegio": college,
                    "lista": "LISTA A",
                    "voti_lista": "250",
                    "elettori": "500",
                    "votanti": "400",
                },
                file_name="camera_proporzionale.txt",
                row_number=row_number,
            )
            for college, row_number in (("ROMA 1", 2), ("ROMA 2", 3))
        ],
    )

    rows = database.municipality_election_audit(
        municipality="ROMA",
        categories=("camera",),
    )

    assert len(rows) == 2
    split = next(row for row in rows if row["data"] == "1994-03-27")
    assert split["parti_rilevate"] == 2
    assert split["aventi_diritto"] == 1000
    assert split["voti_risultato"] == 500
    assert split["data_riferimento"] == "1992-04-05"
    assert split["rapporto_aventi_diritto_riferimento"] == 1.0
    assert split["data_precedente"] == "1992-04-05"
    assert split["votanti_precedenti"] == 800
    assert split["rapporto_votanti_precedenti"] == 1.0
    assert split["votanti_comparabili"] is True
    assert split["mappa_collegi_versione"] == "camera-mattarellum-1993-corrected"
    assert split["fonti_confini_ids"] == [
        "camera-boundaries-1993-536",
        "camera-boundaries-1993-536-correction",
    ]
    assert split["fonte_confini_id"] == "camera-boundaries-1993-536"
    assert split["stato"] == "pass"

    monkeypatch.setattr(main, "database", database)
    response = TestClient(main.app).get(
        "/api/v1/history/audit/municipality",
        params={"comune": "ROMA", "category": "camera"},
    )
    assert response.status_code == 200
    assert response.json()["elections_checked"] == 2
    assert response.json()["voter_tolerance"] == 0.35
    assert response.json()["passed"] == 2


def test_municipality_audit_uses_nearest_complete_split_election(tmp_path) -> None:
    database = Database(tmp_path / "nearest.sqlite3")
    for election_date, electors in (
        (date(1992, 4, 5), 800),
        (date(1994, 3, 27), 1000),
        (date(1996, 4, 21), 1020),
    ):
        database.replace_archive(
            entry("camera", election_date, f"camera-{election_date:%Y%m%d}.zip"),
            sha256=str(election_date),
            rows=[
                source_row(
                    {
                        "collegio": college,
                        "lista": "LISTA A",
                        "voti_lista": str(electors // 4),
                        "elettori": str(electors // 2),
                        "votanti": str(electors // 3),
                    },
                    row_number=row_number,
                )
                for row_number, college in enumerate(("ROMA 1", "ROMA 2"), start=2)
            ],
        )

    rows = database.municipality_election_audit(
        municipality="ROMA",
        categories=("camera",),
    )
    current = next(row for row in rows if row["data"] == "1996-04-21")
    assert current["data_riferimento"] == "1994-03-27"
    assert current["aventi_diritto_riferimento"] == 1000
    assert current["rapporto_aventi_diritto_riferimento"] == 1.02


def test_municipality_audit_flags_adjacent_voter_outlier_and_accepts_tolerance(
    tmp_path,
) -> None:
    database = Database(tmp_path / "voter-comparison.sqlite3")
    elections = (
        (date(1992, 4, 5), 800),
        (date(1994, 3, 27), 400),
        (date(1996, 4, 21), 820),
    )
    for election_date, voters in elections:
        database.replace_archive(
            entry("camera", election_date, f"camera-{election_date:%Y%m%d}.zip"),
            sha256=str(election_date),
            rows=[
                source_row(
                    {
                        "collegio": "ROMA 1",
                        "lista": "LISTA A",
                        "voti_lista": "300",
                        "elettori": "1000",
                        "votanti": str(voters),
                    }
                )
            ],
        )

    strict = database.municipality_election_audit(
        municipality="ROMA",
        categories=("camera",),
        voter_tolerance=0.35,
    )
    middle = next(row for row in strict if row["data"] == "1994-03-27")
    assert middle["data_precedente"] == "1992-04-05"
    assert middle["data_successiva"] == "1996-04-21"
    assert middle["rapporto_votanti_precedenti"] == 0.5
    assert middle["rapporto_votanti_successivi"] == 0.487805
    assert middle["votanti_comparabili"] is False
    assert middle["stato"] == "warning"

    tolerant = database.municipality_election_audit(
        municipality="ROMA",
        categories=("camera",),
        voter_tolerance=0.55,
    )
    middle = next(row for row in tolerant if row["data"] == "1994-03-27")
    assert middle["votanti_comparabili"] is True
    assert middle["stato"] == "pass"


def test_municipality_audit_prefers_same_date_other_chamber(tmp_path) -> None:
    database = Database(tmp_path / "same-date-reference.sqlite3")
    for category, election_date, voters in (
        ("camera", date(1992, 4, 5), 800),
        ("camera", date(1994, 3, 27), 400),
        ("senato", date(1994, 3, 27), 420),
        ("camera", date(1996, 4, 21), 820),
    ):
        database.replace_archive(
            entry(category, election_date, f"{category}-{election_date:%Y%m%d}.zip"),
            sha256=f"{category}-{election_date}",
            rows=[
                source_row(
                    {
                        "collegio": "ROMA 1",
                        "lista": "LISTA A",
                        "voti_lista": "300",
                        "elettori": "1000",
                        "votanti": str(voters),
                    }
                )
            ],
        )

    camera_rows = database.municipality_election_audit(
        municipality="ROMA",
        categories=("camera",),
        voter_tolerance=0.10,
    )
    camera = next(row for row in camera_rows if row["data"] == "1994-03-27")
    assert camera["metodo_riferimento"] == "same_date_other_chamber"
    assert camera["tipo_elezione_riferimento"] == "senato"
    assert camera["metodo_confronto_votanti"] == "same_date_other_chamber"
    assert camera["tipo_elezione_stessa_data"] == "senato"
    assert camera["votanti_stessa_data"] == 420
    assert camera["rapporto_votanti_stessa_data"] == 0.952381
    assert camera["data_precedente"] is None
    assert camera["data_successiva"] is None
    assert camera["votanti_comparabili"] is True
    assert camera["stato"] == "pass"

    senate_rows = database.municipality_election_audit(
        municipality="ROMA",
        categories=("senato",),
        voter_tolerance=0.10,
    )
    assert len(senate_rows) == 1
    senate = senate_rows[0]
    assert senate["tipo_elezione_stessa_data"] == "camera"
    assert senate["rapporto_votanti_stessa_data"] == 1.05
    assert senate["stato"] == "pass"


def test_municipality_audit_reads_legacy_fragments_without_mutating_them(tmp_path) -> None:
    database = Database(tmp_path / "legacy.sqlite3")
    database.replace_archive(
        entry("senato", date(2001, 5, 13), "senato-20010513.zip"),
        sha256="legacy",
        rows=[
            source_row(
                {
                    "collegio": "Firenze Nord",
                    "lista": "LISTA A",
                    "voti_lista": "60",
                    "elettori": "100",
                    "votanti": "80",
                },
                municipality="Firenze Nord",
            )
        ],
    )
    with database.connect() as connection:
        connection.execute(
            "UPDATE election_results SET municipality='Firenze Nord', "
            "municipality_key='firenze_nord'"
        )
        connection.commit()

    rows = database.municipality_election_audit(
        municipality="FIRENZE",
        categories=("senato",),
    )

    assert len(rows) == 1
    with database.connect() as connection:
        stored = connection.execute(
            "SELECT municipality FROM election_results"
        ).fetchone()["municipality"]
    assert stored == "Firenze Nord"


def test_municipality_audit_reads_legacy_reggio_di_calabria_label(tmp_path) -> None:
    database = Database(tmp_path / "reggio.sqlite3")
    database.replace_archive(
        entry("camera", date(2001, 5, 13), "camera-20010513.zip"),
        sha256="reggio",
        rows=[
            source_row(
                {
                    "coll": "Reggio Calabria - Sud",
                    "lista": "LISTA A",
                    "voti_lista": "60",
                    "elettori": "100",
                    "votanti": "80",
                },
                municipality="Parte di Comune REGGIO DI CALABRIA",
            )
        ],
    )
    with database.connect() as connection:
        connection.execute(
            "UPDATE election_results SET municipality="
            "'Parte di Comune REGGIO DI CALABRIA', "
            "municipality_key='parte_di_comune_reggio_di_calabria'"
        )
        connection.commit()

    rows = database.municipality_election_audit(
        municipality="REGGIO CALABRIA",
        categories=("camera",),
    )

    assert len(rows) == 1


def test_official_municipality_page_verifies_split_party_totals(
    tmp_path, monkeypatch
) -> None:
    database = Database(tmp_path / "official-page.sqlite3")
    rows = []
    for municipality, electors, voters, party_a, party_b, row_number in (
        ("ROMA I", 500, 450, 100, 200, 2),
        ("ROMA II", 600, 500, 150, 250, 4),
    ):
        rows.extend(
            [
                source_row(
                    {
                        "collegio": municipality,
                        "lista": party,
                        "voti_lista": str(votes),
                        "elettori": str(electors),
                        "votanti": str(voters),
                    },
                    row_number=row_number + offset,
                    municipality=municipality,
                )
                for offset, (party, votes) in enumerate(
                    (("LISTA A", party_a), ("LISTA B", party_b))
                )
            ]
        )
    database.replace_archive(
        entry("camera", date(1958, 5, 25), "camera-19580525.zip"),
        sha256="official-page",
        rows=rows,
    )

    settings = Settings(
        data_dir=Path(tmp_path),
        database_path=tmp_path / "official-page.sqlite3",
        request_interval_seconds=0,
        request_timeout_seconds=1,
        catalogue_ttl_seconds=60,
        max_archive_bytes=1024,
        max_uncompressed_bytes=1024,
    )
    service = EligendoService(settings, database)
    official_page = PageResult(
        source_url="https://elezionistorico.interno.gov.it/index.php?tpel=C",
        retrieved_at=datetime.now(timezone.utc),
        election=ElectionInfo(code="C", name="Camera", date=date(1958, 5, 25)),
        geography=Geography(
            regione="LAZIO",
            provincia="ROMA",
            comune="ROMA",
        ),
        summary={"elettori": 1100, "votanti": 950},
        records=[
            ResultRecord(record_type="list", name="LISTA A", votes=250),
            ResultRecord(record_type="list", name="LISTA B", votes=450),
            ResultRecord(record_type="total", name="TOTALI", votes=700),
        ],
    )
    monkeypatch.setattr(service, "fetch_page", lambda url, store: official_page)
    monkeypatch.setattr(main, "service", service)

    response = TestClient(main.app).post(
        "/api/v1/history/audit/official-municipality-page",
        json={
            "url": official_page.source_url,
            "store": False,
            "relative_tolerance": 0,
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["stato"] == "exact_match"
    assert result["partiti_confrontati"] == 2
    assert result["partiti_coincidenti"] == 2
    assert result["partiti_non_coincidenti"] == 0
    assert result["pagine_ufficiali"] == 1
    assert result["riepilogo"] == [
        {
            "campo": "aventi_diritto",
            "ufficiale": 1100,
            "ricostruito": 1100,
            "scarto": 0,
            "scarto_relativo": 0.0,
            "coincide": True,
        },
        {
            "campo": "votanti",
            "ufficiale": 950,
            "ricostruito": 950,
            "scarto": 0,
            "scarto_relativo": 0.0,
            "coincide": True,
        },
        {
            "campo": "voti_validi",
            "ufficiale": 700,
            "ricostruito": 700,
            "scarto": 0,
            "scarto_relativo": 0.0,
            "coincide": True,
        },
    ]

    component_urls = [
        "https://elezionistorico.interno.gov.it/index.php?tpel=C&part=1",
        "https://elezionistorico.interno.gov.it/index.php?tpel=C&part=2",
    ]
    components = {
        component_urls[0]: official_page.model_copy(
            update={
                "source_url": component_urls[0],
                "summary": {"elettori": 500, "votanti": 450},
                "records": [
                    ResultRecord(record_type="list", name="LISTA A", votes=100),
                    ResultRecord(record_type="list", name="LISTA B", votes=200),
                    ResultRecord(record_type="total", name="TOTALI", votes=300),
                ],
            }
        ),
        component_urls[1]: official_page.model_copy(
            update={
                "source_url": component_urls[1],
                "summary": {"elettori": 600, "votanti": 500},
                "records": [
                    ResultRecord(record_type="list", name="LISTA A", votes=150),
                    ResultRecord(record_type="list", name="LISTA B", votes=250),
                    ResultRecord(record_type="total", name="TOTALI", votes=400),
                ],
            }
        ),
    }
    monkeypatch.setattr(
        service,
        "fetch_page",
        lambda url, store: components[url],
    )
    batch_response = TestClient(main.app).post(
        "/api/v1/history/audit/official-municipality-pages",
        json={"urls": component_urls, "store": False},
    )
    assert batch_response.status_code == 200
    batch = batch_response.json()
    assert batch["stato"] == "exact_match"
    assert batch["pagine_ufficiali"] == 2
    assert batch["insieme_completo"] is False
    assert batch["source_urls"] == component_urls
    assert batch["partiti_coincidenti"] == 2

    corrected_components = dict(components)
    corrected_components[component_urls[1]] = components[
        component_urls[1]
    ].model_copy(update={"summary": {"elettori": 700, "votanti": 550}})
    monkeypatch.setattr(
        service,
        "fetch_page",
        lambda url, store: corrected_components[url],
    )
    service.verify_official_municipality_pages(
        component_urls,
        store=True,
        complete_set=True,
    )
    corrected = database.municipality_election_audit(
        municipality="ROMA",
        categories=("camera",),
        province="ROMA",
    )[0]
    assert corrected["fonte_aggregazione"] == "official_municipality_pages"
    assert corrected["aventi_diritto"] == 1200
    assert corrected["votanti"] == 1000
    assert corrected["aventi_diritto_open_data"] == 1100
    assert corrected["votanti_open_data"] == 950
    assert corrected["verifica_ufficiale_pagine"] == 2
    with database.connect() as connection:
        stored_results = connection.execute(
            """SELECT result_type, subject, votes
                 FROM official_municipality_results
                 ORDER BY subject"""
        ).fetchall()
    assert [tuple(row) for row in stored_results] == [
        ("list", "LISTA A", 250),
        ("list", "LISTA B", 450),
    ]
    service.close()


def test_official_verification_queue_is_resumable_and_marks_complete_work(
    tmp_path, monkeypatch
) -> None:
    database = Database(tmp_path / "queue.sqlite3")
    database.replace_archive(
        entry("camera", date(1958, 5, 25), "camera-19580525.zip"),
        sha256="queue",
        rows=[
            source_row(
                {"lista": "LISTA A", "voti_lista": "70", "votanti": "90"},
                municipality="ROMA I",
            ),
            source_row(
                {"lista": "LISTA A", "voti_lista": "30", "votanti": "40"},
                municipality="ROMA II",
                row_number=3,
            ),
        ],
    )

    changed = database.seed_official_verification_queue(
        category="camera", election_date=date(1958, 5, 25)
    )
    assert changed == 1
    database.seed_official_verification_queue(
        category="camera", election_date=date(1958, 5, 25)
    )
    count, queued = database.official_verification_queue(
        category="camera",
        election_date=date(1958, 5, 25),
        status="pending",
        limit=10,
        offset=0,
    )
    assert count == 1
    assert queued[0]["comune"] == "ROMA"
    assert queued[0]["stato"] == "pending"

    settings = Settings(
        data_dir=Path(tmp_path),
        database_path=tmp_path / "queue.sqlite3",
        request_interval_seconds=0,
        request_timeout_seconds=1,
        catalogue_ttl_seconds=60,
        max_archive_bytes=1024,
        max_uncompressed_bytes=1024,
    )
    service = EligendoService(settings, database)
    official_page = PageResult(
        source_url="https://elezionistorico.interno.gov.it/index.php?tpel=C",
        retrieved_at=datetime.now(timezone.utc),
        election=ElectionInfo(code="C", name="Camera", date=date(1958, 5, 25)),
        geography=Geography(regione="LAZIO", provincia="ROMA", comune="ROMA"),
        summary={"votanti": 90},
        records=[
            ResultRecord(record_type="list", name="LISTA A", votes=100),
            ResultRecord(record_type="total", name="TOTALI", votes=100),
        ],
    )
    monkeypatch.setattr(service, "fetch_page", lambda url, store: official_page)
    result = service.verify_official_municipality_page(
        official_page.source_url, store=True, complete_set=True
    )
    assert result["stato"] == "exact_match"
    count, completed = database.official_verification_queue(
        category="camera",
        election_date=date(1958, 5, 25),
        status="verified",
        limit=10,
        offset=0,
    )
    assert count == 1
    assert completed[0]["fonti"] == [official_page.source_url]
    service.close()


def test_official_pages_keep_homonymous_municipalities_separate(
    tmp_path, monkeypatch
) -> None:
    database = Database(tmp_path / "homonyms.sqlite3")
    cases = (
        ("BRESCIA", 334, 304, (("DC", 216), ("PSI", 39))),
        ("TRENTO", 164, 162, (("DC", 144), ("PSI", 1))),
    )
    rows = [
        source_row(
            {
                "lista": party,
                "voti_lista": str(votes),
                "elettori": str(electors),
                "votanti": str(voters),
            },
            row_number=2 + case_index * 2 + party_index,
            region=None,
            province=province,
            municipality="BRIONE",
        )
        for case_index, (province, electors, voters, parties) in enumerate(cases)
        for party_index, (party, votes) in enumerate(parties)
    ]
    database.replace_archive(
        entry("camera", date(1958, 5, 25), "camera-19580525.zip"),
        sha256="homonyms",
        rows=rows,
    )
    settings = Settings(
        data_dir=Path(tmp_path),
        database_path=tmp_path / "homonyms.sqlite3",
        request_interval_seconds=0,
        request_timeout_seconds=1,
        catalogue_ttl_seconds=60,
        max_archive_bytes=1024,
        max_uncompressed_bytes=1024,
    )
    service = EligendoService(settings, database)
    pages = {}
    for province, electors, voters, parties in cases:
        url = f"https://elezionistorico.interno.gov.it/index.php?tpel=C&province={province}"
        pages[url] = PageResult(
            source_url=url,
            retrieved_at=datetime.now(timezone.utc),
            election=ElectionInfo(code="C", name="Camera", date=date(1958, 5, 25)),
            geography=Geography(provincia=province, comune="BRIONE"),
            summary={"elettori": electors, "votanti": voters},
            records=[
                ResultRecord(record_type="list", name=party, votes=votes)
                for party, votes in parties
            ] + [
                ResultRecord(
                    record_type="total",
                    name="TOTALI",
                    votes=sum(votes for _, votes in parties),
                ),
            ],
        )
    monkeypatch.setattr(service, "fetch_page", lambda url, store: pages[url])

    for url in pages:
        result = service.verify_official_municipality_page(
            url, store=True, complete_set=True
        )
        assert result["stato"] == "exact_match"

    for province, electors, voters, _ in cases:
        audit = database.municipality_election_audit(
            municipality="BRIONE",
            categories=("camera",),
            province=province,
        )[0]
        assert audit["aventi_diritto"] == electors
        assert audit["votanti"] == voters
        assert audit["fonte_aggregazione"] == "official_municipality_pages"

    with database.connect() as connection:
        keys = {
            row[0]
            for row in connection.execute(
                "SELECT municipality_key FROM official_municipality_verifications"
            )
        }
    assert keys == {"p:brescia|brione", "p:trento|brione"}
    with pytest.raises(ValueError, match="same province"):
        service.verify_official_municipality_pages(list(pages), store=False)
    first_url = next(iter(pages))
    pages[first_url] = pages[first_url].model_copy(
        update={"geography": Geography(comune="BRIONE")}
    )
    with pytest.raises(ValueError, match="province, region, or constituency"):
        service.verify_official_municipality_page(first_url, store=False)
    service.close()


def _settings(tmp_path, name: str) -> Settings:
    return Settings(
        data_dir=Path(tmp_path),
        database_path=tmp_path / name,
        request_interval_seconds=0,
        request_timeout_seconds=1,
        catalogue_ttl_seconds=60,
        max_archive_bytes=1024,
        max_uncompressed_bytes=1024,
    )


def _mattarellum_page(
    url: str,
    *,
    constituency: str,
    label: str,
    college: str,
    electors: int,
    voters: int,
    parties: tuple[tuple[str, int], ...],
) -> PageResult:
    """A 1994 Chamber page: constituency and municipality, no province or region."""
    return PageResult(
        source_url=url,
        retrieved_at=datetime.now(timezone.utc),
        election=ElectionInfo(code="C", name="Camera", date=date(1994, 3, 27)),
        geography=Geography(
            area="ITALIA",
            circoscrizione=constituency,
            comune=label,
            query_codes={"tpel": "C", "lev1": "15", "lev2": college},
        ),
        summary={"elettori": electors, "votanti": voters},
        records=[
            ResultRecord(record_type="list", name=party, votes=votes)
            for party, votes in parties
        ]
        + [
            ResultRecord(
                record_type="total",
                name="TOTALI",
                votes=sum(votes for _, votes in parties),
            )
        ],
    )


def test_constituency_only_pages_reunite_split_rome(tmp_path, monkeypatch) -> None:
    """Rome 1994: pieces labelled differently on each page sum to one municipality."""
    database = Database(tmp_path / "rome-1994.sqlite3")
    pieces = (
        # Open Data label, website label, college, electors, voters, FI, PDS
        ("ROMA", "Roma centro", "1", 1000, 800, 300, 400),
        ("ROMA", "Roma - Trieste", "2", 900, 700, 350, 250),
        ("PARTE DI COMUNE DI ROMA", "Parte di Comune ROMA", "12", 700, 600, 200, 300),
    )
    rows = []
    for index, (od_label, _, college, electors, voters, fi, pds) in enumerate(pieces):
        for offset, (party, votes) in enumerate((("FORZA ITALIA", fi), ("PDS", pds))):
            rows.append(
                source_row(
                    {
                        "collegio": f"Roma - collegio {college}",
                        "lista": party,
                        "voti_lista": str(votes),
                        "elettori": str(electors),
                        "votanti": str(voters),
                    },
                    row_number=2 + index * 2 + offset,
                    region=None,
                    province=None,
                    municipality=od_label,
                    circoscrizione="LAZIO 1",
                )
            )
    # Ciampino shares college 12 with a piece of Rome and must stay separate.
    rows.append(
        source_row(
            {
                "collegio": "Roma - collegio 12",
                "lista": "FORZA ITALIA",
                "voti_lista": "90",
                "elettori": "300",
                "votanti": "250",
            },
            row_number=50,
            region=None,
            province=None,
            municipality="CIAMPINO",
            circoscrizione="LAZIO 1",
        )
    )
    database.replace_archive(
        entry("camera", date(1994, 3, 27), "camera-19940327.zip"),
        sha256="rome-1994",
        rows=rows,
    )
    service = EligendoService(_settings(tmp_path, "rome-1994.sqlite3"), database)
    base = "https://elezionistorico.interno.gov.it/index.php?tpel=C&lev2="
    pages = {
        f"{base}{college}": _mattarellum_page(
            f"{base}{college}",
            constituency="LAZIO 1",
            label=label,
            college=college,
            electors=electors,
            voters=voters,
            parties=(("FORZA ITALIA", fi), ("PDS", pds)),
        )
        for _, label, college, electors, voters, fi, pds in pieces
    }
    monkeypatch.setattr(service, "fetch_page", lambda url, store: pages[url])

    result = service.verify_official_municipality_pages(
        list(pages), store=True, complete_set=True
    )

    assert result["stato"] == "exact_match"
    assert result["comune"] == "ROMA"
    assert result["circoscrizione"] == "LAZIO 1"
    assert result["pagine_ufficiali"] == 3
    assert [row["ufficiale"] for row in result["riepilogo"]] == [2600, 2100, 1800]
    assert [row["ricostruito"] for row in result["riepilogo"]] == [2600, 2100, 1800]
    assert [component["etichetta"] for component in result["componenti"]] == [
        "Roma centro",
        "Roma - Trieste",
        "Parte di Comune ROMA",
    ]
    assert [component["codici"]["lev2"] for component in result["componenti"]] == [
        "1",
        "2",
        "12",
    ]
    with database.connect() as connection:
        keys = [
            row[0]
            for row in connection.execute(
                "SELECT municipality_key FROM official_municipality_verifications"
            )
        ]
    assert keys == ["c:lazio_1|roma"]

    audit = database.municipality_election_audit(
        municipality="ROMA",
        categories=("camera",),
        province="ROMA",
        constituency="LAZIO 1",
    )[0]
    assert audit["fonte_aggregazione"] == "official_municipality_pages"
    assert audit["verifica_ufficiale_pagine"] == 3
    service.close()


def test_constituency_keeps_homonymous_municipalities_separate(
    tmp_path, monkeypatch
) -> None:
    database = Database(tmp_path / "castro.sqlite3")
    cases = (
        ("LOMBARDIA 2", 1100, 950, (("LEGA NORD", 400), ("PDS", 300))),
        ("PUGLIA", 2200, 1900, (("FORZA ITALIA", 900), ("PDS", 800))),
    )
    rows = [
        source_row(
            {
                "lista": party,
                "voti_lista": str(votes),
                "elettori": str(electors),
                "votanti": str(voters),
            },
            row_number=2 + case_index * 2 + party_index,
            region=None,
            province=None,
            municipality="CASTRO",
            circoscrizione=constituency,
        )
        for case_index, (constituency, electors, voters, parties) in enumerate(cases)
        for party_index, (party, votes) in enumerate(parties)
    ]
    database.replace_archive(
        entry("camera", date(1994, 3, 27), "camera-19940327.zip"),
        sha256="castro",
        rows=rows,
    )
    database.seed_official_verification_queue(
        category="camera", election_date=date(1994, 3, 27)
    )
    count, queued = database.official_verification_queue(
        category="camera",
        election_date=date(1994, 3, 27),
        status="pending",
        limit=10,
        offset=0,
    )
    assert count == 2
    assert {row["circoscrizione"] for row in queued} == {"LOMBARDIA 2", "PUGLIA"}

    service = EligendoService(_settings(tmp_path, "castro.sqlite3"), database)
    base = "https://elezionistorico.interno.gov.it/index.php?tpel=C&c="
    pages = {
        f"{base}{index}": _mattarellum_page(
            f"{base}{index}",
            constituency=constituency,
            label="CASTRO",
            college="1",
            electors=electors,
            voters=voters,
            parties=parties,
        )
        for index, (constituency, electors, voters, parties) in enumerate(cases)
    }
    monkeypatch.setattr(service, "fetch_page", lambda url, store: pages[url])
    for url in pages:
        result = service.verify_official_municipality_page(
            url, store=True, complete_set=True
        )
        assert result["stato"] == "exact_match"

    with database.connect() as connection:
        keys = {
            row[0]
            for row in connection.execute(
                "SELECT municipality_key FROM official_municipality_verifications"
            )
        }
    assert keys == {"c:lombardia_2|castro", "c:puglia|castro"}
    count, _ = database.official_verification_queue(
        category="camera",
        election_date=date(1994, 3, 27),
        status="verified",
        limit=10,
        offset=0,
    )
    assert count == 2
    with pytest.raises(ValueError, match="same constituency"):
        service.verify_official_municipality_pages(list(pages), store=False)
    service.close()


def test_rome_completeness_needs_closure_and_legal_count(tmp_path, monkeypatch) -> None:
    """Three of Rome's 24 pieces: the decree registry flags the missing 21."""
    from app import district_registry
    from app.district_registry import REGISTRY_FIELDS, registry_rows

    database = Database(tmp_path / "rome-checks.sqlite3")
    pieces = (
        ("ROMA", "Roma centro", "1", 1000, 800, 300, 400),
        ("ROMA", "Roma - Trieste", "2", 900, 700, 350, 250),
        ("PARTE DI COMUNE DI ROMA", "Parte di Comune ROMA", "12", 700, 600, 200, 300),
    )
    rows = [
        source_row(
            {
                "collegio": f"Roma - collegio {college}",
                "lista": party,
                "voti_lista": str(votes),
                "elettori": str(electors),
                "votanti": str(voters),
            },
            row_number=2 + index * 2 + offset,
            region=None,
            province=None,
            municipality=od_label,
            circoscrizione="LAZIO 1",
        )
        for index, (od_label, _, college, electors, voters, fi, pds) in enumerate(pieces)
        for offset, (party, votes) in enumerate((("FORZA ITALIA", fi), ("PDS", pds)))
    ]
    database.replace_archive(
        entry("camera", date(1994, 3, 27), "camera-19940327.zip"),
        sha256="rome-checks",
        rows=rows,
    )
    service = EligendoService(_settings(tmp_path, "rome-checks.sqlite3"), database)
    base = "https://elezionistorico.interno.gov.it/index.php?tpel=C&lev2="
    pages = [
        _mattarellum_page(
            f"{base}{college}",
            constituency="LAZIO 1",
            label=label,
            college=college,
            electors=electors,
            voters=voters,
            parties=(("FORZA ITALIA", fi), ("PDS", pds)),
        )
        for _, label, college, electors, voters, fi, pds in pieces
    ]

    # With the shipped 1993 registry, Rome has 24 colleges and only 3 pages were given.
    result = service.verify_official_page_results(pages, store=False, complete_set=True)
    assert result["stato"] == "exact_match"
    assert result["pezzi_open_data"] == 3
    legal = result["verifica_conteggio_legale"]
    assert legal["stato"] == "mismatch"
    assert legal["collegi_legali"] == list(range(1, 25))
    assert legal["collegi_pagine"] == [1, 2, 12]
    assert result["completezza"] == "incomplete"
    assert result["completezza_motivi"] == ["college_closure_not_available", "legal_piece_count"]

    # A registry that lists exactly these colleges, plus closed college pages: complete.
    monkeypatch.setattr(district_registry, "REGISTRY_DIR", tmp_path)
    registry_rows.cache_clear()
    with (tmp_path / "camera-mattarellum-1993-corrected.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=REGISTRY_FIELDS)
        writer.writeheader()
        for college in (1, 2, 12):
            writer.writerow({"map_version": "camera-mattarellum-1993-corrected", "geography": "LAZIO 1",
                             "college": college, "municipality": "ROMA", "entry_type": "zone"})
    try:
        closures = {page.source_url: {"status": "closed", "parent_url": f"{page.source_url}&parent"} for page in pages}
        result = service.verify_official_page_results(
            pages, store=True, complete_set=True, closures=closures
        )
        assert result["verifica_conteggio_legale"]["stato"] == "pass"
        assert result["verifica_chiusura_collegi"]["stato"] == "pass"
        assert result["completezza"] == "complete"
        with database.connect() as connection:
            stored = connection.execute(
                "SELECT completeness FROM official_municipality_verifications"
            ).fetchone()[0]
        assert stored == "complete"

        closures[pages[2].source_url] = {"status": "mismatch"}
        result = service.verify_official_page_results(
            pages, store=False, complete_set=True, closures=closures
        )
        assert result["completezza_motivi"] == ["college_closure_fail"]
    finally:
        registry_rows.cache_clear()
    service.close()


def test_two_ballot_page_compares_lists_and_pairs_abbreviations(tmp_path, monkeypatch) -> None:
    """Regional 1995: lists and president on one page; Open Data abbreviates a list."""
    database = Database(tmp_path / "regional.sqlite3")
    rows = [
        source_row(
            {"lista": party, "voti_lista": str(votes), "elettori": "18022", "votanti": "14637"},
            row_number=2 + index,
            region="EMILIA-ROMAGNA",
            province="REGGIO EMILIA",
            municipality="ALBINEA",
        )
        for index, (party, votes) in enumerate((("PDS", 6000), ("FED.DEI VERDI", 784), ("FORZA ITALIA", 4000)))
    ]
    database.replace_archive(entry("regionali", date(1995, 4, 23), "regionali-19950423.zip"), sha256="r", rows=rows)
    service = EligendoService(_settings(tmp_path, "regional.sqlite3"), database)
    page = PageResult(
        source_url="https://elezionistorico.interno.gov.it/index.php?tpel=R&albinea",
        retrieved_at=datetime.now(timezone.utc),
        election=ElectionInfo(code="R", name="Regionali", date=date(1995, 4, 23)),
        geography=Geography(regione="EMILIA-ROMAGNA", provincia="REGGIO NELL'EMILIA", comune="ALBINEA"),
        summary={"elettori": 18022, "votanti": 14637},
        records=[
            ResultRecord(record_type="candidate", name="CANDIDATO A", votes=7000),
            ResultRecord(record_type="candidate", name="CANDIDATO B", votes=6007),
            ResultRecord(record_type="list", name="PDS", votes=6000),
            ResultRecord(record_type="list", name="FEDERAZIONE DEI VERDI", votes=784),
            ResultRecord(record_type="list", name="FORZA ITALIA", votes=4000),
            ResultRecord(record_type="total", name="TOTALE CANDIDATI", votes=13007),
            ResultRecord(record_type="total", name="TOTALE LISTE", votes=10784),
        ],
    )

    result = service.verify_official_page_results([page], store=False, complete_set=True)

    assert result["stato"] == "exact_match"
    assert result["voti_validi_base"] == "sum_of_list"
    assert [row["ufficiale"] for row in result["riepilogo"]] == [18022, 14637, 10784]
    verdi = next(row for row in result["partiti"] if row["partito_ufficiale"] == "FEDERAZIONE DEI VERDI")
    assert verdi["partito_ricostruito"] == "FED.DEI VERDI"
    assert verdi["abbinamento"] == "abbreviation"
    assert result["partiti_coincidenti"] == result["partiti_confrontati"] == 3
    service.close()


def test_open_data_without_province_is_matched_on_region(tmp_path) -> None:
    """Regional 2024 (Liguria): Open Data leaves the province empty."""
    database = Database(tmp_path / "liguria.sqlite3")
    rows = [
        source_row(
            {"lista": "LISTA A", "voti_lista": "100", "elettori": "300", "votanti": "200", "circoscrizione": "GENOVA"},
            region="LIGURIA",
            province=None,
            municipality="ARENZANO",
        )
    ]
    database.replace_archive(entry("regionali", date(2024, 10, 27), "regionali-20241027.zip"), sha256="l", rows=rows)
    layer = database.municipality_election_layer(
        municipality="ARENZANO", category="regionali", election_date=date(2024, 10, 27),
        province="GENOVA", region="LIGURIA", constituency="GENOVA",
    )
    assert layer is not None and layer["aventi_diritto"] == 300
    other = database.municipality_election_layer(
        municipality="ARENZANO", category="regionali", election_date=date(2024, 10, 27),
        province="GENOVA", region="PIEMONTE",
    )
    assert other is None


def test_documented_label_correction_separates_cortenuova(tmp_path) -> None:
    """1996: both sources label Cortenuova (Treviglio, college 19) as CORTENOVA."""
    from app.label_corrections import page_municipality

    database = Database(tmp_path / "cortenuova.sqlite3")
    rows = [
        source_row(
            {"collegio": college, "lista": "LISTA A", "voti_lista": str(votes), "elettori": str(electors), "votanti": str(votes)},
            row_number=2 + index,
            region=None,
            province=None,
            municipality="CORTENOVA",
            circoscrizione="LOMBARDIA 2",
        )
        for index, (college, electors, votes) in enumerate((("Morbegno", 1043, 800), ("Treviglio", 1216, 900)))
    ]
    database.replace_archive(entry("camera", date(1996, 4, 21), "camera-19960421.zip"), sha256="c", rows=rows)

    lecco = database.municipality_election_layer(
        municipality="CORTENOVA", category="camera", election_date=date(1996, 4, 21), constituency="LOMBARDIA 2")
    bergamo = database.municipality_election_layer(
        municipality="CORTENUOVA", category="camera", election_date=date(1996, 4, 21), constituency="LOMBARDIA 2")
    assert (lecco["aventi_diritto"], lecco["parti_rilevate"]) == (1043, 1)
    assert (bergamo["aventi_diritto"], bergamo["parti_rilevate"]) == (1216, 1)

    page = _mattarellum_page(
        "https://elezionistorico.interno.gov.it/index.php?tpel=C&lev2=19",
        constituency="LOMBARDIA 2", label="CORTENOVA", college="19", electors=1216, voters=900,
        parties=(("LISTA A", 900),),
    ).model_copy(update={"election": ElectionInfo(code="C", name="Camera", date=date(1996, 4, 21))})
    assert page_municipality("camera", page) == "CORTENUOVA"
    college_12 = page.model_copy(update={"geography": page.geography.model_copy(
        update={"query_codes": {"lev2": "12"}})})
    assert page_municipality("camera", college_12) == "CORTENOVA"

    database.seed_official_verification_queue(category="camera", election_date=date(1996, 4, 21))
    _, queued = database.official_verification_queue(
        category="camera", election_date=date(1996, 4, 21), status="pending", limit=10, offset=0)
    assert sorted(row["comune"] for row in queued) == ["CORTENOVA", "CORTENUOVA"]


def test_reseeding_the_queue_drops_stale_pending_items(tmp_path) -> None:
    database = Database(tmp_path / "stale.sqlite3")
    database.replace_archive(
        entry("camera", date(1994, 3, 27), "camera-19940327.zip"),
        sha256="s",
        rows=[source_row({"lista": "LISTA A", "voti_lista": "10"}, region=None, province=None,
                         municipality="CASTRO", circoscrizione="PUGLIA")],
    )
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO official_verification_queue(category, election_date, round, municipality,
                   municipality_key, updated_at) VALUES ('camera', '1994-03-27', -1, 'CASTRO', 'castro', 'x')""")
        connection.commit()
    database.seed_official_verification_queue(category="camera", election_date=date(1994, 3, 27))
    count, queued = database.official_verification_queue(
        category="camera", election_date=date(1994, 3, 27), status=None, limit=10, offset=0)
    assert count == 1
    assert queued[0]["circoscrizione"] == "PUGLIA"


def test_candidate_preference_files_never_supply_list_votes(tmp_path) -> None:
    """Regional 2020 (Toscana): the CandidDiLista file repeats each list's votes per candidate."""
    from app.archive import is_preference_file

    assert is_preference_file("RegionaliToscana_CandidDiLista.xlsx#Foglio1")
    assert is_preference_file("Regionali_AltreRegioni_candidDiLista.txt")
    assert not is_preference_file("RegionaliToscana_Scrutini.xlsx#Foglio1")
    assert not is_preference_file("Liste&Candidati_10032024.txt")

    database = Database(tmp_path / "toscana.sqlite3")
    common = {"elettori": "4630", "votanti": "2946"}
    rows = [
        source_row(
            {"lista": "LEGA SALVINI PREMIER", "voti_lista": "701", **common},
            file_name="RegionaliToscana_Scrutini.xlsx#Foglio1",
            region="TOSCANA", province="AREZZO", municipality="ANGHIARI",
        )
    ] + [
        source_row(
            {"lista": "LEGA SALVINI PREMIER", "voti_lista": "701", "cognome": name, **common},
            file_name="RegionaliToscana_CandidDiLista.xlsx#Foglio1",
            row_number=2 + index,
            region="TOSCANA", province="AREZZO", municipality="ANGHIARI",
        )
        for index, name in enumerate(("CECCARDI", "CASUCCI", "MANNESCHI", "TASSI"))
    ]
    database.replace_archive(entry("regionali", date(2020, 9, 20), "regionali-20200920.zip"), sha256="t", rows=rows)

    layer = database.municipality_election_layer(
        municipality="ANGHIARI", category="regionali", election_date=date(2020, 9, 20),
        province="AREZZO", region="TOSCANA",
    )
    assert layer["fonte_file"] == "RegionaliToscana_Scrutini.xlsx#Foglio1"
    assert layer["voti_risultato"] == 701


def test_documented_repeated_rows_are_dropped_once(tmp_path) -> None:
    """Senate 1983 (Abruzzo): the Open Data file prints the PSDI row twice."""
    database = Database(tmp_path / "senato1983.sqlite3")
    rows = [
        source_row(
            {"collegio": college, "lista": party, "voti_lista": str(votes), "elettori": "1463", "votanti": "978"},
            row_number=2 + index,
            region="ABRUZZO", province="L'AQUILA", municipality=municipality,
        )
        for index, (college, municipality, party, votes) in enumerate((
            ("AVEZZANO", "AIELLI", "DC", 487),
            ("AVEZZANO", "AIELLI", "PSDI", 5),
            ("AVEZZANO", "AIELLI", "PSDI", 5),
            ("L'AQUILA-SULMONA", "ACCIANO", "PSDI", 7),
            ("L'AQUILA-SULMONA", "ACCIANO", "PSDI", 7),
        ))
    ]
    database.replace_archive(entry("senato", date(1983, 6, 26), "senato-19830626.zip"), sha256="s", rows=rows)

    aielli = database.municipality_election_layer(
        municipality="AIELLI", category="senato", election_date=date(1983, 6, 26), region="ABRUZZO")
    assert aielli["voti_risultato"] == 492
    # Outside the documented colleges nothing is dropped.
    acciano = database.municipality_election_layer(
        municipality="ACCIANO", category="senato", election_date=date(1983, 6, 26), region="ABRUZZO")
    assert acciano["voti_risultato"] == 14


def test_source_corrections_script_cleans_a_stored_database(tmp_path, monkeypatch) -> None:
    import importlib.util
    import sqlite3
    import sys as _sys

    path = tmp_path / "stored.sqlite3"
    database = Database(path)
    rows = [
        source_row({"lista": "LEGA", "voti_lista": "701", "elettori": "4630", "votanti": "2946"},
                   file_name="RegionaliToscana_Scrutini.xlsx#Foglio1",
                   region="TOSCANA", province="AREZZO", municipality="ANGHIARI"),
        source_row({"lista": "LEGA", "voti_lista": "701", "cognome": "TASSI", "elettori": "4630", "votanti": "2946"},
                   file_name="RegionaliToscana_CandidDiLista.xlsx#Foglio1", row_number=3,
                   region="TOSCANA", province="AREZZO", municipality="ANGHIARI"),
    ]
    database.replace_archive(entry("regionali", date(2020, 9, 20), "regionali-20200920.zip"), sha256="t", rows=rows)
    # A database imported before the correction: add a repeated Senate 1983 row by hand.
    database.replace_archive(entry("senato", date(1983, 6, 26), "senato-19830626.zip"), sha256="s", rows=[
        source_row({"collegio": "TERAMO", "lista": "PSDI", "voti_lista": "57", "elettori": "9", "votanti": "8"},
                   region="ABRUZZO", province="TERAMO", municipality="ALBA ADRIATICA"),
    ])
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO election_results(catalogue_id, election_date, category, region, municipality, "
            "municipality_key, college, result_type, subject, subject_key, votes, source_file, source_row) "
            "SELECT catalogue_id, election_date, category, region, municipality, municipality_key, college, "
            "result_type, subject, subject_key, votes, source_file, source_row + 1 FROM election_results "
            "WHERE category='senato'")

    spec = importlib.util.spec_from_file_location("apply_source_corrections", "scripts/apply_source_corrections.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def count(where: str) -> int:
        with sqlite3.connect(path) as connection:
            return connection.execute(f"SELECT COUNT(*) FROM election_results WHERE {where}").fetchone()[0]

    monkeypatch.setattr(_sys, "argv", ["apply_source_corrections.py", "--database", str(path)])
    module.main()
    assert count("source_file LIKE '%CandidDiLista%'") == 1 and count("category='senato'") == 2

    monkeypatch.setattr(_sys, "argv", ["apply_source_corrections.py", "--database", str(path), "--write"])
    module.main()
    assert count("source_file LIKE '%CandidDiLista%'") == 0
    assert count("category='senato'") == 1
    assert count("source_file LIKE '%Scrutini%'") == 1


def test_unique_pages_counts_a_unit_stored_under_two_urls_once() -> None:
    """Senate 1948: each Rome college page was crawled under two URL forms."""
    from app.service import unique_pages

    def page(url: str, **codes: str) -> PageResult:
        return PageResult(
            source_url=url,
            retrieved_at=datetime.now(timezone.utc),
            election=ElectionInfo(code="S", name="Senato", date=date(1948, 4, 18)),
            geography=Geography(regione="LAZIO", comune="ROMA", query_codes=codes),
            summary={},
            records=[],
        )

    first = page("https://example/?levsut3=4&es3=N&lev2=5&ne3=50700900", lev2="5", ne3="50700900", levsut3="4")
    copy = page("https://example/?levsut3=3&es3=S&lev2=5&ne3=50700900", lev2="5", ne3="50700900", levsut3="3")
    other = page("https://example/?lev2=6&ne3=60700900", lev2="6", ne3="60700900")
    no_codes = page("https://example/a")
    assert unique_pages([first, copy, other, no_codes, no_codes]) == [first, other, no_codes]


def test_export_takes_website_figures_and_falls_back_to_open_data(tmp_path, monkeypatch) -> None:
    import csv as _csv
    import gzip
    import importlib.util
    import json as _json
    import sys as _sys

    path = tmp_path / "export.sqlite3"
    database = Database(path)
    common = {"elettori": "1000", "votanti": "800"}
    rows = [
        # Verified on the website below; Open Data has one vote less for LISTA B.
        source_row({"lista": "LISTA A", "voti_lista": "500", **common}, region="LAZIO", province="ROMA", municipality="ANZIO"),
        source_row({"lista": "LISTA B", "voti_lista": "249", **common}, row_number=3, region="LAZIO", province="ROMA", municipality="ANZIO"),
        # Not on the website: exported from Open Data.
        source_row({"lista": "LISTA A", "voti_lista": "70", "elettori": "100", "votanti": "90"}, row_number=4,
                   region="LAZIO", province="ROMA", municipality="NEMI"),
        # Off-site voters stored like a municipality.
        source_row({"lista": "LISTA A", "voti_lista": "7", "elettori": "9", "votanti": "8"}, row_number=5,
                   region="FUORI SEDE", province="ROMA (LAZIO)", municipality="ROMA"),
        # A misspelt label of a website municipality whose Open Data was not found.
        source_row({"lista": "LISTA A", "voti_lista": "40", "elettori": "60", "votanti": "50"}, row_number=6,
                   region="LAZIO", province="ROMA", municipality="CIAMPINNO"),
    ]
    database.replace_archive(entry("europee", date(2024, 6, 9), "europee-20240609.zip"), sha256="e", rows=rows)
    service = EligendoService(_settings(tmp_path, "export.sqlite3"), database)

    def page(name: str, records: list, electors: int, voters: int) -> PageResult:
        return PageResult(
            source_url=f"https://elezionistorico.interno.gov.it/index.php?tpel=E&{name}",
            retrieved_at=datetime.now(timezone.utc),
            election=ElectionInfo(code="E", name="Europee", date=date(2024, 6, 9)),
            geography=Geography(regione="LAZIO", provincia="ROMA", comune=name),
            summary={"elettori": electors, "votanti": voters},
            records=records + [ResultRecord(record_type="total", name="TOTALE", votes=sum(r.votes for r in records))],
        )

    service.verify_official_page_results([page("ANZIO", [
        ResultRecord(record_type="list", name="LISTA A", votes=500),
        ResultRecord(record_type="list", name="LISTA B", votes=250),
    ], 1000, 800)], store=True, complete_set=True)
    service.verify_official_page_results([page("CIAMPINO", [
        ResultRecord(record_type="list", name="LISTA A", votes=40),
    ], 60, 50)], store=True, complete_set=True)
    service.close()

    spec = importlib.util.spec_from_file_location("export_municipality_dataset", "scripts/export_municipality_dataset.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out = tmp_path / "out"
    monkeypatch.setattr(_sys, "argv", ["export", "--database", str(path), "--category", "europee", "--out", str(out)])
    module.main()

    def read(name: str) -> list[dict]:
        with gzip.open(out / name, "rt", encoding="utf-8") as handle:
            return list(_csv.DictReader(handle))

    places = {row["comune"]: row for row in read("municipalities_europee.csv.gz")}
    assert places["ANZIO"]["fonte"] == "website" and places["ANZIO"]["stato_verifica"] == "mismatch"
    assert places["CIAMPINO"]["stato_verifica"] == "local_data_missing"
    assert (places["NEMI"]["fonte"], places["NEMI"]["aventi_diritto"]) == ("open_data", "100")
    assert places["ROMA"]["unita"] == "fuori_sede"
    assert "CIAMPINNO" not in places
    votes = {(row["comune"], row["soggetto"]): row for row in read("votes_europee.csv.gz")}
    lista_b = votes[("ANZIO", "LISTA B")]
    assert (lista_b["voti"], lista_b["voti_open_data"], lista_b["stato_confronto"]) == ("250", "249", "mismatch")
    assert lista_b["quota"] == str(round(250 / 750, 6))
    assert votes[("CIAMPINO", "LISTA A")]["voti"] == "40"
    manifest = _json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    skipped = manifest["categories"]["europee"]["open_data_rows_skipped_as_possible_duplicates"]
    assert skipped == [{"data": "2024-06-09", "open_data": "CIAMPINNO", "website": ["CIAMPINO"]}]
