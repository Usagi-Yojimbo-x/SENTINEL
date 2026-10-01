"""V-25 — the CRS obligor rating, removed from the live contracts.

The manuscript names `rating.grade` and `rating.pd` and INV-5 says the CRS owns
them: the form carried the bank model's response verbatim and nothing here ever
derived one. Removed because nothing read it either — no rule, no variable, no
output — so the only thing it did was invite a placeholder. Every fixture case
had a stub grade with pd 0.0, which asserts the borrower cannot default.

Bring it back when something consumes it. Case2's `case_input.json` still holds a
real response (`grade 14`, `pd 0.314`); extra keys are ignored on load, so it
sits there harmlessly until then.
"""

from typing import Literal

from pydantic import BaseModel, Field

DATE_FORMAT = "Date in YYYY-MM-DD format, e.g. 2026-07-20."

# The bank's own obligor model owns this. Nothing here is derived from the
# variables above — the grade and the PD arrive from the CRS and are consumed as
# given (E10). Computing either from the ratios would be reimplementing a model
# that already exists, which INV-5 forbids.

# Internal obligor grade (내부 차주등급). A bank's own scale, distinct from any
# bureau's — 1 is best.
CRS_GRADE = Literal[
    "1", "2", "3", "4", "5", "6", "7", "8",
    "9", "10", "11", "12", "13", "14", "15",
]


class Rating(BaseModel):
    """V-25 — the CRS's obligor grade and default probability.

    Not the bureau's grade. `CreditBureau.corp_grade` is NICE D&B's AAA–D ladder
    read off a commercial report; this is the bank's internal obligor scale, a
    different judgement by a different owner. They are kept as separate types so
    a rule keyed on one cannot silently accept the other.

    `confidence` and `rationale` are deliberately absent: a CRS returns a grade,
    not a self-assessment of it. So are the reasons it gave. V-25 names
    `rating.grade` and `rating.pd` and nothing else, and E10 asks how the CRS's
    inputs map and who owns access — it does not say what the response contains.
    A field the manuscript does not specify would be interface surface invented
    on this side of a call that does not happen here.

    `as_of` is the one addition, and it is this repo's rather than the
    manuscript's: a fetched judgement with no date cannot be aged.
    """

    grade: CRS_GRADE = Field(
        description="Internal obligor grade (차주등급), 1–15. 1 is best. This is "
        "the bank's own scale, "
        "not NICE's AAA–D — do not enter a bureau grade here.",
        json_schema_extra={"code": "V-25", "path": "rating.grade"},
    )
    pd: float = Field(
        ge=0.0,
        le=1.0,
        description="Probability of default (부도확률) over a 12-month horizon, "
        "as a fraction: 0.0182 is "
        "1.82%. Not a percentage.",
        json_schema_extra={"code": "V-25", "path": "rating.pd"},
    )
    as_of: str = Field(description="Date the rating was retrieved. " + DATE_FORMAT)


