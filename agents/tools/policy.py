"""Stage 5 — the policy check. Every threshold the pipeline reads, in one place.

Turns stages 2 and 4's numbers into the flags the scenario set calls
`expected_flags`.

**No threshold is written here** — every number comes from
`policy_config.yaml`, which tags each one `bank`, `fixture` or `inferred`. Most
are still placeholders; read that file before trusting one.

A flag is an observation, not a verdict. Stage 5 also owes a recommendation and
a routing reason; both are decisions (§13).
"""

from pathlib import Path
from typing import get_args

from ..confidence import Evidence
from ..schema import CORP_GRADE, CreditCase, Derived
from ..utils import load_config

POLICY_CONFIG_PATH = Path(__file__).resolve().parent.parent.parent / "policy_config.yaml"

# Best to worst, straight off the contract, so "at or below BB" is an index
# comparison rather than a hand-kept second list that could disagree with it.
GRADE_ORDER = list(get_args(CORP_GRADE))


def _flag(code: str, detail: str) -> Evidence:
    """A fired flag. `warn`, never `fail` — calling it a failure is a decision."""
    return Evidence(name=code, status="warn", detail=detail)


def check_policy(
    case: CreditCase, derived: Derived, config: dict | None = None
) -> list[Evidence]:
    """Every policy threshold over one finished case; returns the flags that fired.

    Args:
        case: the finished L1 contract.
        derived: L2 and L4 together, as the orchestrator assembles them.
        config: optional override, for tests that pin a threshold.
    """
    cfg = config or load_config(POLICY_CONFIG_PATH)
    t = {k: v["value"] for k, v in cfg["thresholds"].items()}
    authority = {k: v["value"] for k, v in cfg["authority"].items()}
    excl = cfg["exclusions"]

    flags: list[Evidence] = []
    fin, limit = derived.fin, derived.limit
    app = case.application

    # --- financial health ----------------------------------------------------
    latest = max((s.fy for s in case.fin.statements), default=None)
    op = next(
        (s.income_statement.operating_income for s in case.fin.statements
         if s.fy == latest), None
    )
    negative_op = op is not None and op.value < 0

    if negative_op:
        flags.append(_flag(
            "NEGATIVE_OPERATING_INCOME",
            f"영업이익 {op.value:,}원 in FY{latest}",
        ))

    # Suppressed by a loss: coverage is below 1 *because* the numerator is
    # negative, and reporting both names one cause twice.
    coverage = fin.interest_coverage.value
    if coverage is not None and coverage < t["interest_coverage_min"] and not (
        negative_op and excl["negative_operating_income_suppresses_coverage"]
    ):
        flags.append(_flag(
            "INTEREST_COVERAGE_BELOW_1",
            f"이자보상배율 {coverage} < {t['interest_coverage_min']}",
        ))

    trend = fin.revenue_trend.value
    if trend is not None and trend < t["revenue_cagr_min_pct"]:
        flags.append(_flag("REVENUE_DECLINING", f"매출 CAGR {trend}%"))

        # A proposal, not a reduction (E18 open).
        if (
            app.request_type == "rollover"
            and trend < t["rollover_line_reduction_cagr_pct"]
        ):
            flags.append(_flag(
                "LINE_REDUCTION_PROPOSED",
                f"기한연장 with CAGR {trend}% < "
                f"{t['rollover_line_reduction_cagr_pct']}% (E18 open)",
            ))

    # `vat_gap` is a DerivedSeries — one value per fiscal year, not a scalar.
    gaps = fin.vat_gap.value or {}
    worst = max(gaps.values(), default=None)
    if worst is not None and worst > t["vat_gap_max_pct"]:
        year = max(gaps, key=lambda k: gaps[k])
        flags.append(_flag(
            "VAT_GAP_ABOVE_THRESHOLD",
            f"신고매출 괴리율 {worst}% in FY{year} > {t['vat_gap_max_pct']}%",
        ))

    # --- the file itself -----------------------------------------------------
    years = len(case.fin.statements)
    if years < t["min_fiscal_years"]:
        flags.append(_flag(
            "THIN_FILE_ONE_YEAR",
            f"{years} fiscal year(s) of statements, need {t['min_fiscal_years']}",
        ))

    age = case.corp.years_in_business
    if age is not None and age < t["startup_years"]:
        flags.append(_flag(
            "STARTUP_TRACK",
            f"업력 {age}년 < {t['startup_years']}년",
        ))

    # --- counterparty --------------------------------------------------------
    if case.tax.arrears_flag:
        flags.append(_flag("TAX_ARREARS", "체납 on the tax certificate (납세증명서)"))

    if case.cb.ceo_delinquency.is_delinquent:
        flags.append(_flag("CEO_DELINQUENCY", "대표이사 연체 on the bureau record"))

    # Exempt when guarantee-backed: a 신용보증기금 / 기술보증기금 letter stands
    # in for the grade. Inferred from the fixture — see the config.
    guaranteed = app.loan_type == "guarantee"
    cutoff = GRADE_ORDER.index(t["grade_cutoff"])
    if GRADE_ORDER.index(case.cb.corp_grade) >= cutoff and not (
        guaranteed and excl["guarantee_exempts_grade_cutoff"]
    ):
        flags.append(_flag(
            "GRADE_AT_OR_BELOW_CUTOFF",
            f"기업신용등급 {case.cb.corp_grade} at or below {t['grade_cutoff']}",
        ))

    if case.guarantee is not None and case.guarantee.letter_verified is False:
        flags.append(_flag(
            "GUARANTEE_UNVERIFIED",
            f"보증서 {case.guarantee.note or '—'} not confirmed with its issuer",
        ))

    # --- limits and authority ------------------------------------------------
    headroom = limit.headroom.value
    if headroom is not None and headroom < 0:
        flags.append(_flag(
            "GROUP_LIMIT_BREACH",
            f"여신한도 headroom {headroom:,.0f}원",
        ))

    # A ladder: name only the top rung crossed.
    if app.amount > authority["hq_max"]:
        flags.append(_flag(
            "AMOUNT_ABOVE_HQ_AUTHORITY",
            f"{app.amount:,}원 > HQ {authority['hq_max']:,}원",
        ))
    elif app.amount > authority["branch_max"]:
        flags.append(_flag(
            "AMOUNT_ABOVE_BRANCH_AUTHORITY",
            f"{app.amount:,}원 > branch {authority['branch_max']:,}원",
        ))

    return flags
