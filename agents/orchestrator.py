"""Runs the pipeline: process a case, derive its variables, report its rating.

The only module that knows the stages exist. Processing does not import credit
eval and credit eval does not import processing — the direction lives here, so
neither stage drags the other's dependencies along.

This is also the only entry point that costs money: `process` reads each
filing's 주석 with a model, which bills on a cache miss. Everything else — the
form, DART, and the statements read from ACODE — is free.
"""

from pathlib import Path

from .credit_eval_agent import evaluate
from .processing_agent import process
from .schema import CreditCase, Derived, Rating

# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent


def run(
    case_dir: Path, as_of: str | None = None, config: dict | None = None
) -> tuple[CreditCase, Derived, Rating]:
    """Process one applicant's case, derive its variables, and report its rating.

    Args:
        case_dir: folder holding case_input.json and the applicant's filings.
        as_of: evaluation date, YYYY-MM-DD. Defaults to today.
        config: optional config override, passed through to the 주석 chain.
    Returns:
        (case, derived, rating). All three, because a derived value is unreadable
        without the case behind it — a 127.96% 부채비율 says nothing without the
        company and the fiscal year it came from — and a grade is unreadable
        without both.
    """
    # The rating comes back from `process` rather than being fetched separately:
    # the form carries it, and the form is read once.
    case, rating = process(case_dir, as_of, config)
    return case, evaluate(case), rating


if __name__ == "__main__":
    case, derived, rating = run(REPO_ROOT / "Raw Files" / "Case2")

    print(f"{case.corp.corp_name}  ({case.corp.reg_number})")
    print(f"  업종 {case.corp.industry_code} · 업력 {case.corp.years_in_business}년")
    print(f"  {case.application.purpose} {case.application.amount:,}원 / "
          f"{case.application.tenor_months}개월")
    print(f"  fiscal years: {[s.fy for s in case.fin.statements]}")

    for name, value in derived.fin.model_dump().items():
        note = f"  [{value['reason']}]" if value["reason"] else ""

        # A DerivedSeries holds one value per fiscal year rather than a scalar,
        # so it prints as a row of years. Formatting it like a DerivedValue is
        # a TypeError, not a bad-looking line — every member of DerivedFin has
        # to be checked, not assumed.
        if isinstance(value["value"], dict):
            years = "  ".join(f"FY{fy} {v:,.2f}" for fy, v in value["value"].items())
            for fy, why in value.get("skipped", {}).items():
                note += f"  [FY{fy}: {why}]"
            print(f"  {name:20} {years}{note}")
            continue

        shown = "—" if value["value"] is None else f"{value['value']:,.2f}"
        for fy, why in value.get("skipped", {}).items():
            note += f"  [FY{fy}: {why}]"
        print(f"  {name:20} {shown:>12}  FY{value['fy']}{note}")

    # L3, printed apart from the variables: this one was fetched, not computed.
    print(f"\n  CRS 차주등급 {rating.grade}  ·  부도확률 {rating.pd:.2%}  (as of {rating.as_of})")
    for factor in rating.contributing_factors:
        print(f"    - {factor}")
