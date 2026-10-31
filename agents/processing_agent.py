"""The processing agent — stages 0 to 3.

A form in, a `CreditCase` plus its L2 variables and stage-3 findings out.
`ui/form.py` writes the form.

**Every figure is typed.** The DART and filing paths are in `archived/`, so
`CaseInput.no_filing` is the only source of financials, exposure and corp
detail, and `_from_form` stamps every `LineItem` as form-sourced.

Free except stage 3's 업종 screen — see `tools/industry.py`.
"""

import sys
from pathlib import Path

from typing import TypeVar

from pydantic import BaseModel

from .confidence import Evidence
from .inventory import case_dir as case_folder, load_case_input
from .schema import (
    FORM_SOURCE,
    BalanceSheet,
    CaseCorp,
    CaseExposure,
    CaseFinancials,
    CaseGuarantee,
    CaseInput,
    Collateral,
    CreditCase,
    DerivedFin,
    Guarantee,
    IncomeStatement,
    IndustryScreen,
    LineItem,
    ManualYear,
    StatementSet,
    VatEntry,
    VatPeriod,
)
from .tools.filtering import check_tenor
from .tools.industry import screen_industry
from .tools.ratios import derive_fin

# Resolve paths relative to this file so the module works regardless of CWD.
REPO_ROOT = Path(__file__).resolve().parent.parent

# How many fiscal years the contract asks for.
YEARS = 3

T = TypeVar("T", bound=BaseModel)

# The borrowing lines that make up existing exposure (기존 여신).
EXPOSURE_PARTS = (
    "short_term_borrowings",
    "long_term_borrowings",
    "current_portion_ltd",
)

DAYS_PER_YEAR = 365.25


def _from_form(value: int, fy: int | None) -> LineItem:
    """Wrap a form-supplied amount as a LineItem that says where it came from.

    `source` names the form rather than a document, so a typed number can never
    be mistaken for one read off a filing. Same reasoning the fixtures used
    before the form replaced them.
    """
    return LineItem(value=value, unit="원", source=FORM_SOURCE, page="-", fy=fy)


class ProcessingResult(BaseModel):
    """Everything stages 0 to 3 produce for one case."""

    case: CreditCase
    fin: DerivedFin
    findings: list[Evidence]
    screen: IndustryScreen | None


def _finish(case: CreditCase, config: dict | None) -> ProcessingResult:
    """Stages 2 and 3 over a finished case.

    Stage 3 runs here rather than in the orchestrator: this agent holds the
    case, has the model access, and owns the score its citation check lands in.
    """
    industry, screen = screen_industry(case, config)
    return ProcessingResult(
        case=case,
        # Stage 2. L4 is the risk agent's and is deliberately not computed here.
        fin=derive_fin(case),
        # Reported, never acted on: §13, no routing is built, so a failed filter
        # must not be able to stop the rest of the pipeline producing variables.
        findings=[check_tenor(case), industry],
        screen=screen,
    )


def _guarantee(form: CaseInput, fy: int | None) -> CaseGuarantee | None:
    """The application's 보증서 as a case-level guarantee.

    None means no letter. A letter for zero is a different thing — an unverified
    one recognizes nothing and still exists.
    """
    letter = form.guarantee_letter
    if letter is None:
        return None

    return CaseGuarantee(
        guarantees=[
            Guarantee(
                provider=letter.issuer,
                kind=letter.kind,
                beneficiary=None,  # on the 보증서, which nothing reads
                amount=_from_form(letter.amount, fy),
            )
        ],
        total=_from_form(letter.amount, fy),
        # 주석 facts a 보증기관 letter says nothing about.
        ceo_personal_guarantee=False,
        ceo_collateral=False,
        note=letter.letter_id,
        letter_verified=letter.verified,
        coverage_ratio=letter.coverage_ratio,
    )


def vat_periods(entries: list[VatEntry], years: int = YEARS) -> list[VatPeriod]:
    """부가세 신고매출 for the most recent `years` fiscal years, newest first."""
    keep = sorted({entry.fy for entry in entries}, reverse=True)[:years]
    return [
        VatPeriod(fy=entry.fy, revenue=_from_form(entry.revenue, entry.fy))
        for entry in sorted(entries, key=lambda e: e.fy, reverse=True)
        if entry.fy in keep
    ]


def from_no_filing(form: CaseInput, as_of: str) -> CreditCase:
    """Build a `CreditCase` from `no_filing`.

    Three absences are structural, not gaps: no 설정금액 on collateral rows (the
    form carries an appraisal, not a registration), no breakdown behind V-17
    (the form states the total), and no 주석 guarantee.
    """
    nf = form.no_filing
    newest_fy = max((year.fy for year in nf.statements), default=None)

    corp = CaseCorp(
        corp_code=form.corp_code,
        corp_name=form.corp_name,
        reg_number=nf.reg_number,
        industry_code=nf.industry_code,
        years_in_business=nf.years_in_business,
        business_purpose=nf.business_purpose,
    )

    def line(value: int | None, fy: int) -> LineItem | None:
        return _from_form(value, fy) if value is not None else None

    def block(model: type[T], year: ManualYear) -> T:
        """One statement block, every line stated, most of them null.

        Built from `model_fields` rather than listed: those contracts are
        required-but-nullable, so a new line must arrive as an explicit None.
        """
        typed = year.model_dump()
        return model(**{
            name: line(typed.get(name), year.fy) for name in model.model_fields
        })

    statements = [
        StatementSet(
            fy=year.fy,
            balance_sheet=block(BalanceSheet, year),
            income_statement=block(IncomeStatement, year),
        )
        for year in sorted(nf.statements, key=lambda y: y.fy, reverse=True)
    ]

    # The recognition ratio (담보인정비율) joins on the collateral type (종류).
    ratios = {item.kind: item.ratio for item in form.recognition_ratios}
    collateral = [
        Collateral(
            kind=item.kind,
            provider=None,
            registered_amount=None,
            note=None,
            appraised_value=_from_form(item.value, newest_fy),
            recognition_ratio=ratios.get(item.kind),
            senior_liens=item.senior_liens,
        )
        for item in form.appraisals
    ]

    exposure = CaseExposure(
        short_term_borrowings=None,
        long_term_borrowings=None,
        current_portion_ltd=None,
        existing_total=line(nf.existing_total, newest_fy),
        group_total=line(form.group_total, newest_fy),
        caps=form.caps,
    )

    case = CreditCase(
        as_of=as_of,
        application=form.application,
        corp=corp,
        fin=CaseFinancials(
            statements=statements, vat_revenue=vat_periods(form.vat_revenue)
        ),
        cb=form.cb,
        tax=form.tax,
        collateral=collateral,
        guarantee=_guarantee(form, newest_fy),
        exposure=exposure,
    )
    return case


def process(
    case_dir: Path, as_of: str | None = None, config: dict | None = None
) -> ProcessingResult:
    """Stages 0 to 3 for one case, from its form alone.

    Args:
        case_dir: folder holding case_input.json.
        as_of: evaluation date, YYYY-MM-DD. Defaults to the form's own.
        config: optional override for the 업종 screen's config.

    Raises:
        ValueError: no `no_filing` block. The DART and filing paths are
            archived, so there is nothing else to build from.
    """
    form = load_case_input(case_dir)

    if form.no_filing is None:
        raise ValueError(
            f"{case_dir} has no `no_filing` block: the filing and DART paths are "
            "archived, so every case must carry its own figures"
        )

    return _finish(from_no_filing(form, as_of or form.as_of), config)


# The demo case when none is named. Case1 and Case2 carry filings and no
# `no_filing` block, so `process` raises on them — this one is a scenario
# fixture and runs.
DEFAULT_CASE = REPO_ROOT / "Raw Files" / "C-2026-000101"


if __name__ == "__main__":
    out = process(case_folder(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_CASE)
    print(out.case.model_dump_json(indent=2, exclude_none=False))
