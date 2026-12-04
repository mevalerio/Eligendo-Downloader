from __future__ import annotations

import hashlib
import html
import re
import threading
import time
from datetime import date
from pathlib import Path
from urllib.parse import urldefrag, urljoin

from bs4 import BeautifulSoup

from .archive import parse_zip_archive
from .catalogue import CATALOGUE_URL, catalogue_matches, parse_catalogue_html
from .config import Settings
from .database import Database
from .district_registry import legal_colleges, page_college_number
from .electoral_laws import DISTRICT_MAP_VERSIONS, ELECTORAL_LAWS, LAW_BY_ID
from .history import ELECTION_CATEGORIES
from .http_client import Download, SafeHttpClient
from .label_corrections import page_municipality
from .schemas import (
    ArchiveImportResult,
    CatalogueEntry,
    HistoryImportResult,
    MunicipalYearImportResult,
    PageResult,
)
from .scraper import parse_page_html
from .utils import canonical_municipality, same_list_name, slug


UNIT_CODE = re.compile(r"(?:lev|ne)\d+")


def unique_pages(pages: list[PageResult]) -> list[PageResult]:
    """One page per website unit.

    The same unit can be stored under two URL forms (the Senate 1948 crawl has
    ``levsut3=4&es3=N`` and ``levsut3=3&es3=S`` copies of each Rome college
    page). The ``lev``/``ne`` codes name the unit, so pages sharing them are one
    page; pages without an ``ne`` (entity) code are told apart by URL.
    """
    seen: set[tuple] = set()
    kept = []
    for page in pages:
        codes = tuple(sorted(
            (name, value) for name, value in page.geography.query_codes.items() if UNIT_CODE.fullmatch(name)
        ))
        has_entity = any(name.startswith("ne") for name, _ in codes)
        identity = (page.election.code, page.election.date, codes) if has_entity else (page.source_url,)
        if identity not in seen:
            seen.add(identity)
            kept.append(page)
    return kept


OFFICIAL_PAGE_CATEGORIES = {
    "C": "camera",
    "S": "senato",
    "E": "europee",
    "R": "regionali",
    "G": "comunali",
}


class EligendoService:
    def __init__(self, settings: Settings, database: Database) -> None:
        self.settings = settings
        self.database = database
        self.http = SafeHttpClient(
            timeout=settings.request_timeout_seconds,
            interval=settings.request_interval_seconds,
        )
        self._catalogue: list[CatalogueEntry] | None = None
        self._catalogue_loaded_at = 0.0
        self._catalogue_lock = threading.Lock()

    def close(self) -> None:
        self.http.close()

    def catalogue(self, *, force: bool = False) -> list[CatalogueEntry]:
        with self._catalogue_lock:
            fresh = (
                self._catalogue is not None
                and time.monotonic() - self._catalogue_loaded_at
                < self.settings.catalogue_ttl_seconds
            )
            if fresh and not force:
                return list(self._catalogue or [])
            download = self.http.get(CATALOGUE_URL)
            self._catalogue = parse_catalogue_html(
                download.content.decode("utf-8", errors="replace")
            )
            self._catalogue_loaded_at = time.monotonic()
            return list(self._catalogue)

    def filtered_catalogue(
        self, *, category: str | None = None, year: int | None = None
    ) -> list[CatalogueEntry]:
        return catalogue_matches(self.catalogue(), category=category, year=year)

    def fetch_page(self, url: str, *, store: bool = False) -> PageResult:
        download = self.http.get(url)
        result = parse_page_html(download.content, download.final_url)
        if store:
            self.database.store_snapshot(result)
        return result

    @staticmethod
    def _value_comparison(
        field: str,
        official: int | None,
        reconstructed: int | None,
        tolerance: float,
    ) -> dict[str, object]:
        if official is None or reconstructed is None:
            return {
                "campo": field,
                "ufficiale": official,
                "ricostruito": reconstructed,
                "scarto": None,
                "scarto_relativo": None,
                "coincide": None,
            }
        difference = reconstructed - official
        relative = abs(difference) / official if official else float(bool(difference))
        return {
            "campo": field,
            "ufficiale": official,
            "ricostruito": reconstructed,
            "scarto": difference,
            "scarto_relativo": round(relative, 8),
            "coincide": relative <= tolerance,
        }

    def verify_official_municipality_page(
        self,
        url: str,
        *,
        store: bool = True,
        relative_tolerance: float = 0.0,
        complete_set: bool = False,
    ) -> dict[str, object]:
        """Compare reconstructed totals with an authoritative municipality page."""
        return self.verify_official_municipality_pages(
            [url],
            store=store,
            relative_tolerance=relative_tolerance,
            complete_set=complete_set,
        )

    def verify_official_municipality_pages(
        self,
        urls: list[str],
        *,
        store: bool = True,
        relative_tolerance: float = 0.0,
        complete_set: bool = False,
        _pages: list[PageResult] | None = None,
        _closures: dict[str, dict[str, object]] | None = None,
    ) -> dict[str, object]:
        """Aggregate official split pages and compare them with local totals."""
        unique_urls = list(dict.fromkeys(urls))
        if not unique_urls:
            raise ValueError("At least one official municipality URL is required.")
        pages = _pages or [self.fetch_page(url, store=store) for url in unique_urls]
        if {page.source_url for page in pages} != set(unique_urls):
            raise ValueError("Cached official pages do not match the requested URLs.")
        pages = unique_pages(pages)
        page = pages[0]
        category = OFFICIAL_PAGE_CATEGORIES.get((page.election.code or "").upper())
        if category is None:
            raise ValueError(
                "Official municipality verification supports Camera, Senato, "
                "Europee, Regionali, and Comunali pages."
            )
        # Split cities publish one page per college piece with labels such as
        # "Roma centro" or "Parte di Comune ROMA"; compare the parent municipality.
        municipality = page_municipality(category, page)
        if not municipality:
            raise ValueError("The official URL must identify one municipality.")
        if not (
            page.geography.provincia
            or page.geography.regione
            or page.geography.circoscrizione
        ):
            raise ValueError(
                "The official page must identify a province, region, or "
                "constituency for a safe comparison."
            )
        # The most specific level both sides publish decides the match; Chamber
        # pages for 1994-2001 publish only the constituency.
        constituency = page.geography.circoscrizione
        for component in pages[1:]:
            component_category = OFFICIAL_PAGE_CATEGORIES.get(
                (component.election.code or "").upper()
            )
            if component_category != category:
                raise ValueError("All official pages must use the same chamber.")
            if component.election.date != page.election.date:
                raise ValueError("All official pages must use the same election date.")
            if slug(page_municipality(category, component) or "") != slug(municipality):
                raise ValueError("All official pages must identify the same municipality.")
            if slug(component.geography.provincia or "") != slug(page.geography.provincia or ""):
                raise ValueError("All official pages must identify the same province.")
            if slug(component.geography.regione or "") != slug(page.geography.regione or ""):
                raise ValueError("All official pages must identify the same region.")
            if slug(component.geography.circoscrizione or "") != slug(
                page.geography.circoscrizione or ""
            ):
                raise ValueError("All official pages must identify the same constituency.")

        audit = self.database.municipality_election_layer(
            municipality=municipality,
            category=category,
            election_date=page.election.date,
            province=page.geography.provincia,
            region=page.geography.regione,
            constituency=constituency,
        )

        official_results: dict[tuple[str, str, int], dict[str, object]] = {}
        for component in pages:
            for record in component.records:
                if record.record_type in ("total", "coalition_total"):
                    continue
                key = (
                    record.record_type,
                    slug(record.name),
                    record.round or -1,
                )
                current = official_results.setdefault(
                    key,
                    {
                        "tipo_risultato": record.record_type,
                        "soggetto": record.name,
                        "turno": record.round,
                        "voti": 0 if record.votes is not None else None,
                        "percentuale": record.percentage,
                        "seggi": 0 if record.seats is not None else None,
                        "componenti": 0,
                    },
                )
                current["componenti"] = int(current["componenti"]) + 1
                if record.votes is not None:
                    current["voti"] = int(current["voti"] or 0) + record.votes
                if record.seats is not None:
                    current["seggi"] = int(current["seggi"] or 0) + record.seats
                if len(pages) > 1:
                    current["percentuale"] = None

        comparison_result_type = (
            str(audit["tipo_risultato"]) if audit is not None else "list"
        )
        official_subjects = {
            key[1]: {"name": row["soggetto"], "votes": row["voti"]}
            for key, row in official_results.items()
            if key[0] == comparison_result_type
            and key[2] in (-1, 1)
            and row["voti"] is not None
        }

        total_records = [
            record.votes
            for component in pages
            for record in component.records
            if record.record_type == "total"
            and record.round in (None, 1)
            and record.votes is not None
        ]
        ballots = {key[0] for key in official_results if key[2] in (-1, 1)} & {"list", "candidate"}
        if len(ballots) > 1:
            # Two ballots on one page (list vote and president, mayor or
            # single-member candidate): the page totals mix both, so compare
            # like with like, the summed votes of the ballot being compared.
            official_valid_votes = sum(int(subject["votes"]) for subject in official_subjects.values())
            valid_votes_basis = f"sum_of_{comparison_result_type}"
        elif total_records:
            valid_votes_basis = "page_total"
            official_valid_votes = sum(total_records)
        else:
            fallback_type = next(
                (
                    result_type
                    for result_type in ("list", "candidate", "option")
                    if any(
                        key[0] == result_type and key[2] in (-1, 1)
                        for key in official_results
                    )
                ),
                comparison_result_type,
            )
            valid_votes_basis = f"sum_of_{fallback_type}"
            official_valid_votes = sum(
                int(row["voti"])
                for key, row in official_results.items()
                if key[0] == fallback_type
                and key[2] in (-1, 1)
                and row["voti"] is not None
            )

        def aggregate_summary(field: str) -> int | None:
            values = [component.summary.get(field) for component in pages]
            if not all(isinstance(value, (int, float)) for value in values):
                return None
            return sum(int(value) for value in values)

        official_electors = aggregate_summary("elettori")
        official_voters = aggregate_summary("votanti")

        local_lists: dict[str, dict[str, object]] = {}
        if audit is not None:
            local_lists = {
                row["subject_key"]: row
                for row in self.database.municipality_party_totals(
                    municipality=municipality,
                    category=category,
                    election_date=page.election.date,
                    source_file=str(audit["fonte_file"]),
                    result_type=str(audit["tipo_risultato"]),
                    round_number=audit["turno"],
                    province=page.geography.provincia,
                    region=page.geography.regione,
                    constituency=constituency,
                )
            }

        comparisons = [
            self._value_comparison(
                "aventi_diritto",
                official_electors,
                int(audit["aventi_diritto"])
                if audit is not None and audit["aventi_diritto"] is not None
                else None,
                relative_tolerance,
            ),
            self._value_comparison(
                "votanti",
                official_voters,
                int(audit["votanti"])
                if audit is not None and audit["votanti"] is not None
                else None,
                relative_tolerance,
            ),
            self._value_comparison(
                "voti_validi",
                official_valid_votes,
                int(audit["voti_risultato"]) if audit is not None else None,
                relative_tolerance,
            ),
        ]

        # Pair lists whose names differ only in how they are written ("FED.DEI VERDI"
        # and "FEDERAZIONE DEI VERDI", a name cut short, an acronym), so a vote
        # difference shows as a difference rather than as two missing lists.
        # Only one-to-one pairings are kept.
        pairs: list[tuple[str, str]] = []
        only_official = sorted(official_subjects.keys() - local_lists.keys())
        only_local = sorted(local_lists.keys() - official_subjects.keys())
        for official_key in only_official:
            candidates = [
                local_key for local_key in only_local
                if same_list_name(str(official_subjects[official_key]["name"]), str(local_lists[local_key]["subject"]))
            ]
            rivals = [
                other for other in only_official
                if candidates and same_list_name(str(official_subjects[other]["name"]), str(local_lists[candidates[0]]["subject"]))
            ]
            if len(candidates) == 1 and rivals == [official_key]:
                pairs.append((official_key, candidates[0]))
        paired_local = {local_key: official_key for official_key, local_key in pairs}
        paired_official = {official_key: local_key for official_key, local_key in pairs}

        parties: list[dict[str, object]] = []
        for key in sorted((official_subjects.keys() | local_lists.keys()) - paired_local.keys()):
            official = official_subjects.get(key)
            local = local_lists.get(paired_official.get(key, key))
            official_votes = int(official["votes"]) if official else None
            local_votes = int(local["votes"]) if local else None
            if official is None:
                party_status = "missing_official"
                difference = None
                relative = None
            elif local is None:
                party_status = "missing_local"
                difference = None
                relative = None
            else:
                difference = local_votes - official_votes
                relative = (
                    abs(difference) / official_votes
                    if official_votes
                    else float(bool(difference))
                )
                if difference == 0:
                    party_status = "match"
                elif relative <= relative_tolerance:
                    party_status = "within_tolerance"
                else:
                    party_status = "mismatch"
            parties.append(
                {
                    "partito_ufficiale": official["name"] if official else None,
                    "partito_ricostruito": local["subject"] if local else None,
                    "voti_ufficiali": official_votes,
                    "voti_ricostruiti": local_votes,
                    "scarto": difference,
                    "scarto_relativo": round(relative, 8) if relative is not None else None,
                    "stato": party_status,
                    "abbinamento": "abbreviation" if key in paired_official else "name",
                }
            )

        party_matches = sum(
            row["stato"] in ("match", "within_tolerance") for row in parties
        )
        party_mismatches = len(parties) - party_matches
        if audit is None:
            status = "local_data_missing"
        elif party_mismatches or any(row["coincide"] is False for row in comparisons):
            status = "mismatch"
        elif any(row["stato"] == "within_tolerance" for row in parties) or any(
            row["scarto"] not in (None, 0) for row in comparisons
        ):
            status = "within_tolerance"
        else:
            status = "exact_match"

        legal_check = self._legal_piece_count(category, municipality, pages)
        closures = (
            _closures
            if _closures is not None
            else self.database.parent_closures_for_children(
                category=category,
                election_date=page.election.date,
                child_urls=[component.source_url for component in pages],
            )
        )
        closure_check = {
            "stato": (
                "not_available"
                if not closures
                else "pass"
                if all(
                    closures.get(component.source_url, {}).get("status") == "closed"
                    for component in pages
                )
                else "fail"
            ),
            "collegi": [
                {
                    "source_url": component.source_url,
                    "pagina_padre": closures.get(component.source_url, {}).get("parent_url"),
                    "etichetta_padre": closures.get(component.source_url, {}).get("parent_label"),
                    "stato": closures.get(component.source_url, {}).get("status"),
                }
                for component in pages
            ],
        }
        reasons = []
        if status != "exact_match":
            reasons.append("piece_match")
        if closure_check["stato"] != "pass":
            reasons.append(f"college_closure_{closure_check['stato']}")
        if legal_check["stato"] == "mismatch":
            reasons.append("legal_piece_count")
        if not complete_set:
            reasons.append("page_set_not_declared_complete")

        verification = {
            "source_url": page.source_url,
            "source_urls": [component.source_url for component in pages],
            "pagine_ufficiali": len(pages),
            "insieme_completo": complete_set,
            "tipo_elezione": category,
            "data": page.election.date,
            "regione": next(
                (component.geography.regione for component in pages if component.geography.regione),
                None,
            ),
            "circoscrizione": next(
                (
                    component.geography.circoscrizione
                    for component in pages
                    if component.geography.circoscrizione
                ),
                None,
            ),
            "provincia": next(
                (
                    component.geography.provincia
                    for component in pages
                    if component.geography.provincia
                ),
                None,
            ),
            "comune": municipality,
            "tolleranza_relativa": relative_tolerance,
            "stato": status,
            "riepilogo": comparisons,
            "voti_validi_base": valid_votes_basis,
            "partiti_confrontati": len(parties),
            "partiti_coincidenti": party_matches,
            "partiti_non_coincidenti": party_mismatches,
            "partiti": parties,
            "completezza": "complete" if not reasons else "incomplete",
            "completezza_motivi": reasons,
            "verifica_chiusura_collegi": closure_check,
            "verifica_conteggio_legale": legal_check,
            "pezzi_open_data": int(audit["parti_rilevate"]) if audit is not None else 0,
            "componenti": [
                {
                    "source_url": component.source_url,
                    "etichetta": component.geography.comune,
                    "collegio": component.geography.collegio,
                    "codici": {
                        key: value
                        for key, value in component.geography.query_codes.items()
                        if key.startswith(("lev", "ne"))
                    },
                    "aventi_diritto": component.summary.get("elettori"),
                    "votanti": component.summary.get("votanti"),
                }
                for component in pages
            ],
            "risultati_ufficiali": sorted(
                official_results.values(),
                key=lambda row: (
                    int(row["turno"] or -1),
                    str(row["tipo_risultato"]),
                    str(row["soggetto"]),
                ),
            ),
        }
        if store:
            self.database.store_official_municipality_verification(verification)
        return verification

    def verify_official_page_results(
        self,
        pages: list[PageResult],
        *,
        store: bool = True,
        relative_tolerance: float = 0.0,
        complete_set: bool = False,
        closures: dict[str, dict[str, object]] | None = None,
    ) -> dict[str, object]:
        """Verify already downloaded pages without fetching them a second time."""
        return self.verify_official_municipality_pages(
            [page.source_url for page in pages],
            store=store,
            relative_tolerance=relative_tolerance,
            complete_set=complete_set,
            _pages=pages,
            _closures=closures,
        )

    @staticmethod
    def _legal_piece_count(
        category: str, municipality: str, pages: list[PageResult]
    ) -> dict[str, object]:
        """Compare the website's college pieces with the decree's college table."""
        page = pages[0]
        geography = (
            page.geography.circoscrizione
            if category == "camera"
            else page.geography.regione
        )
        legal = legal_colleges(
            category=category,
            year=page.election.date.year,
            municipality=municipality,
            geography=geography,
        )
        numbers = [
            page_college_number(
                category,
                component.election.date.year,
                component.geography.collegio,
                component.geography.query_codes,
            )
            for component in pages
        ]
        website = sorted({number for number in numbers if number is not None})
        if legal is None:
            return {"stato": "not_available", "collegi_pagine": website}
        legal_set = legal["collegi"]
        if not legal_set:
            outcome = "not_found"
        elif len(website) == len(pages):
            outcome = "pass" if website == legal_set else "mismatch"
        else:
            outcome = "pass" if len(pages) == len(legal_set) else "mismatch"
        return {
            "stato": outcome,
            "mappa_collegi_versione": legal["mappa_collegi_versione"],
            "collegi_legali": legal_set,
            "collegi_pagine": website,
            "pagine": len(pages),
            "fonti_ids": legal["fonti_ids"],
        }

    def electoral_laws(self) -> list[dict[str, object]]:
        law_dir = self.settings.data_dir / "electoral_laws"
        rows: list[dict[str, object]] = []
        for law in ELECTORAL_LAWS:
            path = law_dir / f"{law.id}.{law.file_format}"
            rows.append(
                {
                    "id": law.id,
                    "date": law.date,
                    "citation": law.citation,
                    "title": law.title,
                    "kind": law.kind,
                    "applies_to": list(law.applies_to),
                    "election_years": law.election_years,
                    "source_url": law.source_url,
                    "download_url": law.download_url,
                    "file_format": law.file_format,
                    "downloaded": path.exists(),
                    "local_path": str(path) if path.exists() else None,
                }
            )
        return rows

    def district_maps(
        self, *, category: str | None = None, year: int | None = None
    ) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for version in DISTRICT_MAP_VERSIONS:
            if category is not None and version.category != category:
                continue
            if year is not None and not version.start_year <= year <= version.end_year:
                continue
            sources = [LAW_BY_ID[source_id] for source_id in version.source_ids]
            rows.append(
                {
                    "id": version.id,
                    "category": version.category,
                    "start_year": version.start_year,
                    "end_year": version.end_year,
                    "geography_level": version.geography_level,
                    "source_ids": list(version.source_ids),
                    "source_citations": [source.citation for source in sources],
                    "source_urls": [source.source_url for source in sources],
                    "notes": version.notes,
                }
            )
        return rows

    def download_electoral_laws(
        self, *, ids: list[str] | None, overwrite: bool
    ) -> dict[str, object]:
        requested_ids = list(dict.fromkeys(ids or [law.id for law in ELECTORAL_LAWS]))
        unknown = sorted(set(requested_ids) - LAW_BY_ID.keys())
        if unknown:
            raise ValueError(f"Unknown electoral-law ids: {', '.join(unknown)}")

        law_dir = self.settings.data_dir / "electoral_laws"
        law_dir.mkdir(parents=True, exist_ok=True)
        files = []
        downloaded = 0
        reused = 0
        for law_id in requested_ids:
            law = LAW_BY_ID[law_id]
            path = law_dir / f"{law.id}.{law.file_format}"
            content_type = None
            was_downloaded = overwrite or not path.exists()
            if was_downloaded:
                response = self.http.get(
                    law.download_url,
                    max_bytes=self.settings.max_archive_bytes,
                )
                content = response.content
                if law.file_format == "html":
                    content = self._complete_gazette_html(response)
                temporary = Path(f"{path}.part")
                temporary.write_bytes(content)
                temporary.replace(path)
                content_type = response.content_type
                downloaded += 1
            else:
                reused += 1
            content = path.read_bytes()
            files.append(
                {
                    "id": law.id,
                    "local_path": str(path),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "bytes": len(content),
                    "content_type": content_type,
                    "downloaded": was_downloaded,
                }
            )
        return {
            "requested": len(requested_ids),
            "downloaded": downloaded,
            "reused": reused,
            "files": files,
        }

    def _complete_gazette_html(self, menu: Download) -> bytes:
        """Combine a Gazzetta act menu and all linked articles into one HTML file."""
        text = menu.content.decode("utf-8", errors="replace")
        soup = BeautifulSoup(text, "html.parser")
        article_urls: list[str] = []
        seen: set[str] = set()
        for link in soup.select('a[href*="caricaArticolo"]'):
            href = link.get("href")
            if not isinstance(href, str):
                continue
            url = urldefrag(urljoin(menu.final_url, href))[0]
            if url not in seen:
                seen.add(url)
                article_urls.append(url)

        sections = [
            '<section data-source-role="act-menu">',
            text,
            "</section>",
        ]
        for index, url in enumerate(article_urls, start=1):
            article = self.http.get(
                url,
                max_bytes=self.settings.max_archive_bytes,
            )
            article_text = article.content.decode("utf-8", errors="replace")
            sections.extend(
                [
                    (
                        f'<section data-source-role="article" '
                        f'data-source-index="{index}" '
                        f'data-source-url="{html.escape(article.final_url, quote=True)}">'
                    ),
                    article_text,
                    "</section>",
                ]
            )
        return (
            "<!doctype html>\n<html><head><meta charset=\"utf-8\">"
            "<title>Official Gazzetta Ufficiale act bundle</title></head><body>\n"
            + "\n".join(sections)
            + "\n</body></html>\n"
        ).encode("utf-8")

    def import_archive(self, *, category: str, election_date: date) -> ArchiveImportResult:
        candidates = [
            entry
            for entry in self.catalogue()
            if entry.category == category and entry.election_date == election_date
        ]
        if not candidates:
            raise ValueError(
                f"Archive not found for category={category!r}, "
                f"election_date={election_date.isoformat()!r}."
            )
        if len(candidates) > 1:
            raise ValueError(
                "More than one archive matches the request; use the catalogue "
                "to identify the required file."
            )
        return self._import_entry(candidates[0])

    def _import_entry(
        self,
        entry: CatalogueEntry,
        *,
        municipality_level_only: bool = False,
    ) -> ArchiveImportResult:
        if entry.election_date is None:
            raise ValueError(f"File {entry.filename!r} has no election date.")
        download = self.http.get(
            entry.download_url, max_bytes=self.settings.max_archive_bytes
        )
        rows = parse_zip_archive(
            download.content,
            max_uncompressed_bytes=self.settings.max_uncompressed_bytes,
            municipality_level_only=municipality_level_only,
        )
        digest = hashlib.sha256(download.content).hexdigest()
        catalogue_id = self.database.replace_archive(entry, sha256=digest, rows=rows)
        party_rows = self.database.party_result_count(catalogue_id)
        result_rows = self.database.election_result_count(catalogue_id)
        return ArchiveImportResult(
            catalogue_id=catalogue_id,
            category=entry.category,
            election_date=entry.election_date,
            filename=entry.filename,
            sha256=digest,
            files=len({row.file_name for row in rows}),
            rows=len(rows),
            party_rows=party_rows,
            result_rows=result_rows,
        )

    def import_history(
        self,
        *,
        categories: list[str],
        start_year: int | None = None,
        end_year: int | None = None,
        skip_existing: bool = True,
        continue_on_error: bool = True,
    ) -> HistoryImportResult:
        requested = list(dict.fromkeys(categories))
        invalid = sorted(set(requested) - ELECTION_CATEGORIES)
        if invalid:
            raise ValueError(f"Unsupported election categories: {', '.join(invalid)}")
        if start_year is not None and end_year is not None and start_year > end_year:
            raise ValueError("start_year must be less than or equal to end_year.")

        entries = [
            entry
            for entry in self.catalogue()
            if (
                entry.category in requested
                and entry.election_date is not None
                and (start_year is None or entry.election_date.year >= start_year)
                and (end_year is None or entry.election_date.year <= end_year)
            )
        ]
        entries.sort(
            key=lambda entry: (
                entry.election_date or date.min,
                entry.category,
                entry.filename,
            )
        )

        imports: list[ArchiveImportResult] = []
        errors: list[dict[str, str]] = []
        skipped = 0
        for entry in entries:
            if skip_existing and self.database.archive_is_normalised(entry):
                skipped += 1
                continue
            try:
                imports.append(
                    self._import_entry(entry, municipality_level_only=True)
                )
            except Exception as exc:
                errors.append(
                    {
                        "category": entry.category,
                        "filename": entry.filename,
                        "election_date": (
                            entry.election_date.isoformat() if entry.election_date else ""
                        ),
                        "error": str(exc),
                    }
                )
                if not continue_on_error:
                    raise

        return HistoryImportResult(
            categories=requested,
            start_year=start_year,
            end_year=end_year,
            archives_found=len(entries),
            archives_imported=len(imports),
            archives_skipped=skipped,
            result_rows=sum(result.result_rows for result in imports),
            imports=imports,
            errors=errors,
        )

    def import_municipal_year(
        self, *, year: int, continue_on_error: bool = True
    ) -> MunicipalYearImportResult:
        entries = self.filtered_catalogue(category="comunali", year=year)
        imports: list[ArchiveImportResult] = []
        errors: list[dict[str, str]] = []
        for entry in entries:
            try:
                imports.append(
                    self._import_entry(entry, municipality_level_only=True)
                )
            except Exception as exc:
                errors.append(
                    {
                        "filename": entry.filename,
                        "election_date": (
                            entry.election_date.isoformat() if entry.election_date else ""
                        ),
                        "error": str(exc),
                    }
                )
                if not continue_on_error:
                    raise
        return MunicipalYearImportResult(
            year=year,
            archives_found=len(entries),
            archives_imported=len(imports),
            party_rows=sum(result.party_rows for result in imports),
            imports=imports,
            errors=errors,
        )
