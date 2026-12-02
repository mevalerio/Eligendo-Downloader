import csv
import importlib.util
from collections import defaultdict
from pathlib import Path

from app import district_registry
from app.district_registry import REGISTRY_FIELDS, legal_colleges, page_college_number, registry_rows

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "extract_district_maps_1993", ROOT / "scripts" / "extract_district_maps_1993.py"
)
extractor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(extractor)


def _colleges(map_version: str) -> dict[tuple[str, str], set[int]]:
    colleges: dict[tuple[str, str], set[int]] = defaultdict(set)
    for row in registry_rows(map_version):
        if row["municipality"]:
            colleges[(row["geography"], row["municipality"])].add(int(row["college"]))
    return colleges


def test_shipped_1993_registry_has_every_college() -> None:
    camera = {(row["geography"], row["college"]) for row in registry_rows("camera-mattarellum-1993-corrected")}
    senate = {(row["geography"], row["college"]) for row in registry_rows("senato-mattarellum-1993-corrected")}
    assert len(camera) == 475
    assert len(senate) == 232


def test_shipped_1993_registry_splits_large_cities() -> None:
    colleges = _colleges("camera-mattarellum-1993-corrected")
    assert colleges[("LAZIO 1", "ROMA")] == set(range(1, 25))
    assert colleges[("CAMPANIA 1", "NAPOLI")] == set(range(1, 10))
    assert colleges[("LOMBARDIA 1", "MILANO")] == set(range(1, 12))
    assert colleges[("PIEMONTE 1", "TORINO")] == set(range(1, 9))
    # Ciampino shares college 12 with a piece of Rome.
    assert colleges[("LAZIO 1", "CIAMPINO")] == {12}


def test_legal_colleges_reads_the_applicable_map(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(district_registry, "REGISTRY_DIR", tmp_path)
    registry_rows.cache_clear()
    with (tmp_path / "camera-mattarellum-1993-corrected.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=REGISTRY_FIELDS)
        writer.writeheader()
        for college, municipality in ((1, "ROMA"), (2, "ROMA"), (12, "ROMA"), (12, "CIAMPINO"), (3, "CASTRO")):
            writer.writerow({"map_version": "camera-mattarellum-1993-corrected", "geography": "LAZIO 1",
                             "college": college, "municipality": municipality, "entry_type": "zone"})
    try:
        roma = legal_colleges(category="camera", year=1996, municipality="Roma", geography="LAZIO 1")
        assert roma["collegi"] == [1, 2, 12]
        assert roma["mappa_collegi_versione"] == "camera-mattarellum-1993-corrected"
        assert legal_colleges(category="camera", year=1996, municipality="CASTRO", geography="PUGLIA")["collegi"] == []
        assert legal_colleges(category="camera", year=1958, municipality="ROMA", geography="LAZIO 1") is None
    finally:
        registry_rows.cache_clear()


def test_extractor_classifies_decree_entries() -> None:
    lines = [
        (271, "( RM-MONTI )"),
        (271, "C RM-PRENESTINO-LABICANO"),
        (256, "{ FI EX-QUART.1 })"),
        (249, "{ PARMA-CIRC.1 )"),
        (170, "PONT-CANAVESE"),
        (170, "SAINT-MARCEL"),
        (170, "BORGARO TORINESE"),
    ]
    entries = extractor.college_entries(lines, 170)
    kinds = [(entry["kind"], entry.get("code"), entry.get("prefix")) for entry in entries]
    assert kinds == [
        ("zone", "RM", None),
        ("zone", "RM", None),
        ("zone", "FI", None),
        ("zone", None, "PARMA"),
        ("zone", None, "PONT"),  # resolved later: PONT is not a split city
        ("zone", None, "SAINT"),
        ("whole", None, None),
    ]


def test_extractor_reads_prose_colleges() -> None:
    salerno = [
        (296, "Comprende i seguenti comuni: Baronissi, Bracigliano,"),
        (296, "Calvanico, Pellezzano e San Mango Piemonte nonchÃ¨ parte del"),
        (296, "territorio del comune di Salerno, delimitata come segue: confine"),
    ]
    entries = extractor.college_entries(salerno, 296)
    assert [e["name"] for e in entries if e["kind"] == "whole"] == [
        "BARONISSI", "BRACIGLIANO", "CALVANICO", "PELLEZZANO", "SAN MANGO PIEMONTE",
    ]
    assert [e["name"] for e in entries if e["kind"] == "described_part"] == ["SALERNO"]
    turin = [(10, "Comprende parte del territoric del comune di Terine"),
             (10, "delimitata come segue: asse corse Regina Margherita (dal")]
    assert [e["name"] for e in extractor.college_entries(turin, 10)] == ["TERINE"]


def test_extractor_name_matching_prefers_edits_and_refuses_ties() -> None:
    names = {extractor.normal(name): name for name in ("DUNO", "MADONE", "BARIANO", "BARZANO'")}
    assert extractor.match_name("DUNE", names) == ("DUNO", 0.75)
    assert extractor.match_name("BARANO", names)[0] is None
    assert extractor.match_name("MADONE", names) == ("MADONE", 1.0)


def test_1993_registry_carries_scan_checked_corrections() -> None:
    camera = _colleges("camera-mattarellum-1993-corrected")
    senate = _colleges("senato-mattarellum-1993-corrected")
    assert camera[("LOMBARDIA 2", "CINO")] == {12}
    assert camera[("LOMBARDIA 2", "CORTENOVA")] == {12}
    # The decree prints CORTENOVA in college 19; the municipality is Cortenuova (BG).
    assert camera[("LOMBARDIA 2", "CORTENUOVA")] == {19}
    assert camera[("LOMBARDIA 2", "TAINO")] == {4}
    assert senate[("PIEMONTE", "BRUINO")] == {6}
    assert senate[("PIEMONTE", "BRUNO")] == {15}


def test_1993_registry_assigns_one_piece_cities_their_own_zones() -> None:
    senate = _colleges("senato-mattarellum-1993-corrected")
    # Padova's PD- zones (college 9) and Taranto's TA- zones (college 10) are one
    # Senate college each; they must not fall to the region's split city.
    assert senate[("VENETO", "PADOVA")] == {9}
    assert senate[("VENETO", "VENEZIA")] == {1, 2}
    assert senate[("VENETO", "VERONA")] == {16}
    assert senate[("PUGLIA", "TARANTO")] == {10}
    assert senate[("PUGLIA", "BARI")] == {1, 2}
    assert senate[("EMILIA-ROMAGNA", "RIMINI")] == {15}
    assert senate[("EMILIA-ROMAGNA", "BOLOGNA")] == {6, 7}


def test_2020_registry_from_official_lists() -> None:
    camera = _colleges("parliament-rosatellum-2020--camera")
    senate = _colleges("parliament-rosatellum-2020--senato")
    assert len({key[0] + str(c) for key, cs in camera.items() for c in cs}) == 147
    assert len({key[0] + str(c) for key, cs in senate.items() for c in cs}) == 74
    assert camera[("LAZIO 1", "ROMA")] == set(range(1, 8))
    assert camera[("LOMBARDIA 1", "MILANO")] == {7, 8, 9}
    assert senate[("LAZIO", "ROMA")] == {2, 3, 4}
    roma = legal_colleges(category="camera", year=2022, municipality="ROMA", geography="LAZIO 1")
    assert roma["mappa_collegi_versione"] == "parliament-rosatellum-2020"
    assert roma["collegi"] == list(range(1, 8))
    assert legal_colleges(category="senato", year=2022, municipality="ROMA", geography="LAZIO")["collegi"] == [2, 3, 4]


def test_registry_matches_bilingual_names_and_renamed_constituencies() -> None:
    bolzano = legal_colleges(
        category="camera", year=2022, municipality="BOLZANO/BOZEN", geography="TRENTINO-ALTO ADIGE/SUDTIROL"
    )
    assert bolzano["collegi"]
    # 2001 pages say ABRUZZO for the constituency the 1993 decree calls ABRUZZI.
    assert legal_colleges(category="camera", year=2001, municipality="AVEZZANO", geography="ABRUZZO")["collegi"]


def test_page_college_number_reads_each_map_numbering() -> None:
    assert page_college_number("camera", 1994, None, {"lev2": "12"}) == 12
    label = "PIEMONTE 1 - U02 (TORINO: CIRCOSCRIZIONE 3 - SAN PAOLO - CENISIA)"
    assert page_college_number("camera", 2022, label, {"lev2": "1", "lev3": "2"}) == 2
    assert page_college_number("camera", 2018, "03 TORINO - ZONA STATISTICA 48", {"lev3": "3"}) == 3
    assert page_college_number("camera", 1958, None, {"lev2": "4"}) is None
