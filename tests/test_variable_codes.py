"""The V-codes on the form models match the manuscript, and the spec agrees.

The codes are documentation — nothing reads one at runtime, they render as form
captions through `ui/form.py`'s `note()`. That is exactly why they need a test:
documentation drifts silently, and this repo already shipped a full set of
invented L0 codes because `PROJECT_SPEC.md` claimed the manuscript did not
enumerate them.

Source of truth: Corporate Loan Multi-Agent System — Logic Specification v0.1,
§1 Data Dictionary. The PDF and a markdown conversion of pp. 4–6 sit in
`context_docs/`, which is gitignored, so the expected values are transcribed
here rather than parsed from it — a test may not depend on a file a fresh clone
does not have.

Pure: no I/O beyond reading PROJECT_SPEC.md, no model call, no network.
"""

import re
from pathlib import Path

from pydantic import BaseModel

from agents.schema import (
    Application,
    CaseInput,
    CreditBureau,
    TaxStatus,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SPEC = REPO_ROOT / "PROJECT_SPEC.md"

# (model, field) -> (code, path), for every field a person types into the form.
# The seven L0 variables with no entry here — corp.reg_number, corp.industry_code,
# corp.years_in_business, fin.statements, collateral[] rows, guarantee, and
# exposure.existing_total — carry no code because nobody types them: they come
# from DART or off the filing, so they have no widget and no caption.
MANUSCRIPT: dict[tuple[type[BaseModel], str], tuple[str, str]] = {
    (Application, "amount"): ("V-01", "application.amount"),
    (Application, "purpose"): ("V-02", "application.purpose"),
    (Application, "tenor_months"): ("V-03", "application.tenor_months"),
    (CaseInput, "vat_revenue"): ("V-08", "fin.vat_revenue"),
    (CreditBureau, "corp_grade"): ("V-09", "cb.corp_grade"),
    (CreditBureau, "corp_delinquency"): ("V-10", "cb.corp_delinquency"),
    (CreditBureau, "ceo_grade"): ("V-11", "cb.ceo_grade"),
    (CreditBureau, "ceo_delinquency"): ("V-12", "cb.ceo_delinquency"),
    (TaxStatus, "arrears_flag"): ("V-13", "tax.arrears_flag"),
    (CaseInput, "appraisals"): ("V-15", "collateral[].appraised_value"),
    (CaseInput, "group_total"): ("V-18", "exposure.group_total"),
}


def stamp(model: type[BaseModel], name: str) -> tuple[str | None, str | None]:
    """The (code, path) a field carries, the way `ui/form.py:note` reads it."""
    extra = model.model_fields[name].json_schema_extra or {}
    return extra.get("code"), extra.get("path")


def test_codes_match_the_manuscript():
    """Every form field carries the code §1 of the manuscript assigns it."""
    actual = {key: stamp(*key) for key in MANUSCRIPT}
    assert actual == MANUSCRIPT


def test_codes_are_unique():
    """No two fields share a code.

    A duplicate is how a renumbering goes wrong: a sequential rewrite can land
    two fields on one code and leave another unused, and nothing else would
    notice.
    """
    codes = [code for code, _ in MANUSCRIPT.values()]
    assert len(codes) == len(set(codes))


def test_no_code_outside_the_manuscript_range():
    """L0 stops at V-18. V-19 does not exist; V-20+ belong to later layers."""
    for code, _ in MANUSCRIPT.values():
        assert 1 <= int(code.removeprefix("V-")) <= 18, code


def spec_table() -> dict[str, str]:
    """The §4 intake table as {code: field}, read out of PROJECT_SPEC.md."""
    rows = {}
    for line in SPEC.read_text(encoding="utf-8").splitlines():
        # | V-01 | `application.amount` | **form** | the applicant |
        # A field cell may carry prose after the code span, as V-14's
        # "`collateral[]` rows" does, so allow anything up to the next pipe.
        match = re.match(r"\|\s*(V-\d\d)\s*\|\s*`([^`]+)`[^|]*\|", line)
        if match and int(match.group(1).removeprefix("V-")) <= 18:
            rows[match.group(1)] = match.group(2)
    return rows


# The §4 table, all eighteen rows — including the seven no person types. The
# spec names the *variable*; a form field's `path` names the widget that
# supplies it, so three rows differ by design: V-08 spans three fiscal years,
# V-13 covers the whole 납세 struct of which the form carries one flag, and V-15
# is one item of a list the form keys by 종류.
SPEC_TABLE = {
    "V-01": "application.amount",
    "V-02": "application.purpose",
    "V-03": "application.tenor_months",
    "V-04": "corp.reg_number",
    "V-05": "corp.industry_code",
    "V-06": "corp.years_in_business",
    "V-07": "fin.statements[3y]",
    "V-08": "fin.vat_revenue[3y]",
    "V-09": "cb.corp_grade",
    "V-10": "cb.corp_delinquency",
    "V-11": "cb.ceo_grade",
    "V-12": "cb.ceo_delinquency",
    "V-13": "tax.*",
    "V-14": "collateral[]",
    "V-15": "collateral[i].appraised_value",
    "V-16": "guarantee",
    "V-17": "exposure.existing_total",
    "V-18": "exposure.group_total",
}


def test_spec_table_agrees_with_the_manuscript():
    """The spec's §4 table and the schema cannot drift apart.

    This is the check that matters. The schema and the spec are two independent
    statements of one numbering, and the failure being repaired here was
    precisely that they were allowed to disagree with the source document and
    with each other. Asserting the whole table — not only the eleven rows that
    also carry a code on a model — is what makes a silent renumber impossible.
    """
    assert spec_table() == SPEC_TABLE


def test_every_form_code_appears_in_the_spec_table():
    """A code on a model is a code the spec accounts for, on the same field."""
    for code, path in MANUSCRIPT.values():
        assert code in SPEC_TABLE, f"{code} carries a form field but no spec row"
        # Same field, allowing the three documented naming differences above.
        assert SPEC_TABLE[code].split("[")[0].rstrip(".*") in path
