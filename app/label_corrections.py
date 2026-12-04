"""Documented corrections of municipality labels that a source gets wrong.

Some labels are wrong in a way that canonicalisation cannot catch because the
wrong label is itself a real municipality. The 1993 Chamber decree misprints
Cortenuova (Bergamo, Treviglio college 19) as CORTENOVA, the name of a
municipality in college 12 near Lecco, and the 1996 and 2001 website pages and
Open Data copy the misprint, merging the two towns. A correction applies only
to the election years, geography and college it names.
"""
from __future__ import annotations

from dataclasses import dataclass

from .district_registry import page_college_number
from .schemas import PageResult
from .utils import canonical_municipality, place_key, slug


@dataclass(frozen=True)
class LabelCorrection:
    category: str
    start_year: int
    end_year: int
    geography: str  # constituency (Chamber) or region (Senate)
    label: str  # the wrong canonical label
    municipality: str  # the municipality it stands for
    college_labels: tuple[str, ...]  # Open Data college names
    college_numbers: tuple[int, ...]  # website college numbers
    reason: str


LABEL_CORRECTIONS = (
    LabelCorrection(
        category="camera",
        start_year=1994,
        end_year=2001,
        geography="LOMBARDIA 2",
        label="CORTENOVA",
        municipality="CORTENUOVA",
        college_labels=("Treviglio",),
        college_numbers=(19,),
        reason=(
            "Legislative Decree 536/1993 prints CORTENOVA among the Bergamo municipalities "
            "of college 19 (Treviglio); the 1996 and 2001 sources copy the misprint"
        ),
    ),
    LabelCorrection(
        category="camera",
        start_year=1994,
        end_year=1994,
        geography="PIEMONTE 2",
        label="XXXXX",
        municipality="ALAGNA VALSESIA",
        college_labels=("Cossato",),
        college_numbers=(),
        reason=(
            "The 1994 proportional Open Data file labels Alagna Valsesia (Cossato college) "
            "XXXXX; its electors, voters and list votes are the website's Alagna Valsesia figures"
        ),
    ),
)


def _applies(
    correction: LabelCorrection,
    *,
    category: str,
    year: int,
    geography: str | None,
    college_label: str | None,
    college_number: int | None,
) -> bool:
    if correction.category != category or not correction.start_year <= year <= correction.end_year:
        return False
    if geography and place_key(geography) != place_key(correction.geography):
        return False
    by_label = college_label is not None and slug(college_label) in {slug(v) for v in correction.college_labels}
    by_number = college_number is not None and college_number in correction.college_numbers
    return by_label or by_number


def corrected_municipality(
    label: str | None,
    *,
    category: str,
    year: int,
    geography: str | None = None,
    college_label: str | None = None,
    college_number: int | None = None,
) -> str | None:
    """Canonical municipality of a label, after any documented correction."""
    canonical = canonical_municipality(label)
    if canonical is None:
        return None
    for correction in LABEL_CORRECTIONS:
        if slug(canonical) == slug(correction.label) and _applies(
            correction,
            category=category,
            year=year,
            geography=geography,
            college_label=college_label,
            college_number=college_number,
        ):
            return correction.municipality
    return canonical


def corrected_label_keys(
    municipality: str, *, category: str | None = None, year: int | None = None
) -> tuple[str, ...]:
    """Stored keys whose rows may be corrected into ``municipality`` (any election if omitted)."""
    return tuple(
        slug(correction.label)
        for correction in LABEL_CORRECTIONS
        if (category is None or correction.category == category)
        and (year is None or correction.start_year <= year <= correction.end_year)
        and slug(correction.municipality) == slug(municipality)
    )


def page_municipality(category: str, page: PageResult) -> str | None:
    """Canonical municipality of a website page, after documented label corrections."""
    year = page.election.date.year
    return corrected_municipality(
        page.geography.comune,
        category=category,
        year=year,
        geography=page.geography.circoscrizione or page.geography.regione,
        college_number=page_college_number(
            category, year, page.geography.collegio, page.geography.query_codes
        ),
    )
