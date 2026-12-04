"""Documented corrections of result rows that a source repeats.

The Senate 1983 Open Data file prints the PSDI row twice for every municipality
of three Abruzzo colleges (Avezzano, Lanciano-Vasto, Teramo), each copy with the
same votes; the website shows the list once. Summing the file would count PSDI
votes twice. A correction names the election, region, colleges and list, and
drops a later row only when it repeats an earlier one exactly (same
municipality, round, list and votes). The raw rows stay in ``archive_rows``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Iterable

from .history import HistoricalResult
from .utils import place_key, slug


@dataclass(frozen=True)
class RepeatedRow:
    category: str
    election_date: date
    region: str
    colleges: tuple[str, ...]
    subject: str
    reason: str


REPEATED_ROWS = (
    RepeatedRow(
        category="senato",
        election_date=date(1983, 6, 26),
        region="ABRUZZO",
        colleges=("AVEZZANO", "LANCIANO-VASTO", "TERAMO"),
        subject="PSDI",
        reason=(
            "The Open Data file repeats the PSDI row, with the same votes, for every "
            "municipality of these colleges; the website shows it once"
        ),
    ),
)


def repeated_row_correction(
    *,
    category: str,
    election_date: date,
    region: str | None,
    college: str | None,
    subject: str | None,
) -> RepeatedRow | None:
    for correction in REPEATED_ROWS:
        if (
            correction.category == category
            and correction.election_date == election_date
            and place_key(region or "") == place_key(correction.region)
            and slug(college or "") in {slug(value) for value in correction.colleges}
            and slug(subject or "") == slug(correction.subject)
        ):
            return correction
    return None


def repeated_row_key(
    *,
    category: str,
    election_date: date,
    region: str | None,
    college: str | None,
    municipality_key: str | None,
    round_number: int | None,
    result_type: str,
    subject: str | None,
    votes: int | None,
) -> tuple | None:
    """Identity of a row covered by a correction; None if no correction applies."""
    if repeated_row_correction(
        category=category, election_date=election_date, region=region, college=college, subject=subject
    ) is None:
        return None
    return (category, election_date, region, college, municipality_key, round_number, result_type,
            slug(subject or ""), votes)


def drop_repeated_rows(results: Iterable[HistoricalResult]) -> list[HistoricalResult]:
    """Results without the documented repeated copies."""
    seen: set[tuple] = set()
    kept = []
    for result in results:
        key = repeated_row_key(
            category=result.category,
            election_date=result.election_date,
            region=result.region,
            college=result.college,
            municipality_key=result.municipality_key,
            round_number=result.round,
            result_type=result.result_type,
            subject=result.subject,
            votes=result.votes,
        )
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        kept.append(result)
    return kept
