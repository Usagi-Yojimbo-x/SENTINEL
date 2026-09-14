"""Runs the pipeline: process a case, derive its variables, report its rating.

The only module that knows the stages exist. Processing does not import credit
eval and credit eval does not import processing — the direction lives here, so
neither stage drags the other's dependencies along.

This is also the only entry point that costs money: `process` reads each
filing's notes (주석) with a model, which bills on a cache miss. Everything else —
the form, DART, and the statements read from ACODE — is free.
"""

from pathlib import Path

from .case_handling import check_case
from .confidence import (
    CONFIDENCE_MIN,
    AgentConfidence,
    Evidence,
    eval_confidence,
    industry_confidence,
    processing_confidence,
)
from .credit_eval_agent import evaluate
from .processing_agent import process
from .schema import CreditCase, Derived, Rating

# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent


def run(
    case_dir: Path, as_of: str | None = None, config: dict | None = None
) -> tuple[CreditCase, Derived, Rating, list[AgentConfidence], list[Evidence]]:
    """Process one applicant's case, derive its variables, and report its rating.

    Args:
        case_dir: folder holding case_input.json and the applicant's filings.
        as_of: evaluation date, YYYY-MM-DD. Defaults to today.
        config: optional config override, passed through to the notes (주석) chain.
    Returns:
        (case, derived, rating, confidences, findings). The first three
        because a derived value is unreadable without the case behind it — a
        127.96% debt ratio (부채비율) says nothing without the company and the
        fiscal year it came from — and a grade is unreadable without both. The
        fourth because INV-3 requires it, and the fifth because a filter nobody
        can see is a filter nobody can audit.
    """
    # The rating comes back from `process` rather than being fetched separately:
    # the form carries it, and the form is read once.
    case, rating = process(case_dir, as_of, config)

    # The manuscript runs its knock-outs right after L1. These are reported and
    # not acted on: §13, no routing is built, so a failed filter must not be
    # able to stop the rest of the pipeline from producing its variables.
    findings, screen = check_case(case)

    derived = evaluate(case)

    # V-30, computed here rather than inside either agent: both functions read a
    # finished contract, so neither stage has to know it is being scored.
    confidences = [processing_confidence(case), eval_confidence(derived)]

    # The screen is scored only when one ran. Its factor is a citation check
    # against the very text the model was shown — `confidence` explains why that
    # and not the model's own opinion of its answer.
    if screen is not None:
        confidences.append(
            industry_confidence(screen, case.corp.business_purpose or "")
        )

    # INV-3, enforced rather than described. An agent output carrying neither a
    # confidence nor a reason for its absence is rejected — this is the only
    # place in the pipeline that can reject one.
    for report in confidences:
        if report.confidence is None and not report.reason:
            raise ValueError(
                f"INV-3: {report.agent} reported no confidence and no reason"
            )
        if report.confidence is not None and not report.rationale:
            raise ValueError(
                f"INV-3: {report.agent} reported a confidence with no rationale"
            )

    return case, derived, rating, confidences, findings


if __name__ == "__main__":
    case, derived, rating, confidences, findings = run(
        REPO_ROOT / "Raw Files" / "Case2"
    )

    print()
    print(f"{case.corp.corp_name}  ({case.corp.reg_number})")
    print(
        f"  industry code (업종) {case.corp.industry_code}"
        f" · business age (업력) {case.corp.years_in_business}년"
    )
    print()
    print("---"*20)
    print()
    print(f"Purpose:  {case.application.purpose} {case.application.amount:,}원 / "
          f"{case.application.tenor_months}개월")
    print(f"  fiscal years: {[s.fy for s in case.fin.statements]}")

    # Printed whatever the outcome, unlike the confidence rationale below: with
    # one filter built, silence on a pass is indistinguishable from a check that
    # never ran.
    print()
    print("---" * 20)
    print()

    for item in findings:
        print(f"  [{item.status:4}] {item.name:12} {item.detail}")

    print()
    print("---" * 20)
    print()

    # Iterate the layers rather than naming `fin`, so adding a sub-model to
    # `Derived` cannot print nothing and go unnoticed — which is exactly what
    # happened when V-26 arrived and this loop still read `derived.fin` alone.
    for layer in Derived.model_fields:
        for name, value in getattr(derived, layer).model_dump().items():
            note = f"  [{value['reason']}]" if value["reason"] else ""
            label = f"{layer}.{name}"

            # A DerivedSeries holds one value per fiscal year rather than a
            # scalar, so it prints as a row of years. Formatting it like a
            # DerivedValue is a TypeError, not a bad-looking line — every member
            # has to be checked, not assumed.
            if isinstance(value["value"], dict):
                years = "  ".join(
                    f"FY{fy} {v:,.2f}" for fy, v in value["value"].items()
                )
                for fy, why in value.get("skipped", {}).items():
                    note += f"  [FY{fy}: {why}]"
                print(f"  {label:28} {years}{note}")
                continue

            shown = "—" if value["value"] is None else f"{value['value']:,.2f}"
            for fy, why in value.get("skipped", {}).items():
                note += f"  [FY{fy}: {why}]"
            print(f"  {label:28} {shown:>18}  FY{value['fy']}{note}")

            # A DerivedTotal shows its working: which collateral type (종류)
            # contributed, which did not, and why. The total alone cannot
            # distinguish a type with no appraisal from one that contributed zero.
            for part in value.get("components", []):
                # Two component shapes: V-26's is keyed by collateral
                # type (종류) and multiplies, V-27's is keyed by cap and
                # subtracts. Dispatch on the key rather than on which variable
                # this is.
                name = part.get("kind") or part["cap"]
                if part.get("reason"):
                    print(f"      {name:16} — {part['reason']}")
                elif "recognized" in part:
                    # The lien term only prints when there is one. A row that
                    # reads `× 0.70 = 1,650,000,000` against a 4.5bn appraisal
                    # is arithmetic nobody can follow, so the deduction has to
                    # be on the line — but "− 0" on every ordinary row would
                    # bury the rows where it matters.
                    lien = part.get("senior_liens") or 0
                    print(
                        f"      {name:16} {part['appraised_value']:>18,}"
                        f"  × {part['ratio']:.2f}"
                        + (f"  − 선순위 {lien:,}" if lien else "")
                        + f"  = {part['recognized']:,.2f}"
                    )
                else:
                    print(
                        f"      {name:16} {part['limit']:>18,}"
                        f"  − {part['committed']:,}  = {part['headroom']:,.2f}"
                    )
            if value.get("policy"):
                print(f"      bank policy: {value['policy']}")

    # V-30, printed apart: this is about the pipeline, not the borrower.
    print()
    for report in confidences:
        shown = "—" if report.confidence is None else f"{report.confidence:.2f}"
        parts = "  ".join(f"{k} {v:.2f}" for k, v in report.factors.items())
        flag = ""
        if report.confidence is not None and report.confidence < CONFIDENCE_MIN:
            # Named, not acted on: no routing is built (§13).
            flag = f"  [below R-53 confidence_min {CONFIDENCE_MIN}]"
        note = f"  [{report.reason}]" if report.reason else ""
        print(f"  confidence.{report.agent:14} {shown:>6}   {parts}{flag}{note}")
        for item in report.rationale:
            if item.status != "pass":
                detail = f" — {item.detail}" if item.detail else ""
                print(f"      [{item.status:4}] {item.name}{detail}")

    # L3, printed apart from the variables: this one was fetched, not computed.
    print(
        f"\n  CRS obligor grade (차주등급) {rating.grade}"
        f"  ·  probability of default (부도확률) {rating.pd:.2%}"
        f"  (as of {rating.as_of})"
    )
