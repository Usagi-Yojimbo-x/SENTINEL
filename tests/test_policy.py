"""Stage 5 — the policy thresholds.

Every test builds a case by hand and asserts which flags fire. Pure: no model
call, no network, no case folder, and the config is read from
`policy_config.yaml` so a test that passes is a test against the numbers the
pipeline actually uses.

What is deliberately *not* asserted: that any flag means anything. A flag is an
observation. Whether `GRADE_AT_OR_BELOW_CUTOFF` declines a loan is stage 6's, and
stage 6 is a person (§13).
"""

import pytest

from agents.risk_agent import assess
from agents.schema import CaseGuarantee, Derived, LendingCaps
from agents.confidence import Evidence
from agents.tools.policy import check_policy, route
from agents.tools.ratios import derive_fin
from tests.cases import case, income_statement, money, statement


def flags(c) -> set[str]:
    """Every flag one case raises, through the real assembly the orchestrator does."""
    collateral_layer, limit = assess(c)
    derived = Derived(fin=derive_fin(c), collateral=collateral_layer, limit=limit)
    return {f.name for f in check_policy(c, derived)}


def healthy(**kw):
    """A case that trips nothing, so any flag in a test came from its own change."""
    kw.setdefault("statements", [statement(2025), statement(2024)])
    return case(**kw)


def test_a_healthy_case_raises_nothing():
    """The common outcome, and it has to stay distinguishable from a broken run."""
    assert flags(healthy()) == set()


# --- financial health --------------------------------------------------------

def test_coverage_below_one_fires():
    thin = statement(2025, income_statement=income_statement(
        2025, operating_income=money(4, fy=2025), interest_expense=money(5, fy=2025)))
    assert "INTEREST_COVERAGE_BELOW_1" in flags(healthy(statements=[thin, statement(2024)]))


def test_a_negative_operating_income_suppresses_the_coverage_flag():
    """One cause, one flag.

    A loss makes the coverage ratio negative, so both rules fire on the same
    fact. Reporting both would let a reader count one problem twice — and the
    fixture set agrees: C-2026-000102 carries NEGATIVE_OPERATING_INCOME alone
    with a coverage of -7.5.
    """
    loss = statement(2025, income_statement=income_statement(
        2025, operating_income=money(-20, fy=2025), interest_expense=money(5, fy=2025)))
    raised = flags(healthy(statements=[loss, statement(2024)]))
    assert "NEGATIVE_OPERATING_INCOME" in raised
    assert "INTEREST_COVERAGE_BELOW_1" not in raised


def test_declining_revenue_fires_and_a_rollover_proposes_a_reduction():
    """Two thresholds on one number, and the second needs `request_type`.

    Any negative CAGR is REVENUE_DECLINING. Below -10% *and* a rollover adds
    LINE_REDUCTION_PROPOSED — a proposal, never a reduction (E18 is open).
    """
    falling = [statement(2025, income_statement=income_statement(
                   2025, revenue=money(50, fy=2025))),
               statement(2024, income_statement=income_statement(
                   2024, revenue=money(100, fy=2024)))]
    new = flags(healthy(statements=falling))
    assert "REVENUE_DECLINING" in new and "LINE_REDUCTION_PROPOSED" not in new

    rolled = flags(healthy(statements=falling, request_type="rollover"))
    assert "LINE_REDUCTION_PROPOSED" in rolled


def test_a_mild_decline_on_a_rollover_proposes_nothing():
    """-10% is the line; a 5% fall is a decline and not a reduction."""
    mild = [statement(2025, income_statement=income_statement(
                2025, revenue=money(95, fy=2025))),
            statement(2024, income_statement=income_statement(
                2024, revenue=money(100, fy=2024)))]
    raised = flags(healthy(statements=mild, request_type="rollover"))
    assert "REVENUE_DECLINING" in raised
    assert "LINE_REDUCTION_PROPOSED" not in raised


# --- the file ----------------------------------------------------------------

def test_one_fiscal_year_is_a_thin_file():
    assert "THIN_FILE_ONE_YEAR" in flags(case(statements=[statement(2025)]))


def test_a_young_company_is_on_the_startup_track():
    assert "STARTUP_TRACK" in flags(healthy(years_in_business=2.0))
    assert "STARTUP_TRACK" not in flags(healthy(years_in_business=3.0))


# --- counterparty ------------------------------------------------------------

def test_tax_arrears_and_ceo_delinquency_fire_from_their_flags():
    assert "TAX_ARREARS" in flags(healthy(arrears=True))
    assert "CEO_DELINQUENCY" in flags(healthy(ceo_delinquent=True))


@pytest.mark.parametrize("grade, fires", [("A", False), ("BB+", False), ("BB", True), ("B", True)])
def test_the_grade_cutoff_is_at_or_below(grade, fires):
    assert ("GRADE_AT_OR_BELOW_CUTOFF" in flags(healthy(corp_grade=grade))) is fires


def test_a_guarantee_exempts_the_grade_cutoff():
    """Inferred from the fixture, and recorded as an inference.

    Three scenario cases sit at or below the cutoff without the flag, and all
    three are `loan_type: guarantee` — a 신용보증기금 / 기술보증기금 letter stands
    in for the borrower's own grade. If the bank says otherwise, the switch is in
    `policy_config.yaml` under `exclusions`.
    """
    assert "GRADE_AT_OR_BELOW_CUTOFF" not in flags(
        healthy(corp_grade="B", loan_type="guarantee")
    )


def test_an_unverified_letter_fires_but_an_unchecked_one_does_not():
    """None is "nobody checked" and must not read as "failed" — stage 1 owns
    verification and does not exist."""
    unverified = CaseGuarantee(guarantees=[], total=None, ceo_personal_guarantee=False,
                               ceo_collateral=False, note="KODIT-1", letter_verified=False)
    unchecked = unverified.model_copy(update={"letter_verified": None})
    assert "GUARANTEE_UNVERIFIED" in flags(healthy(guarantee=unverified))
    assert "GUARANTEE_UNVERIFIED" not in flags(healthy(guarantee=unchecked))


# --- limits and authority ----------------------------------------------------

def test_a_negative_headroom_is_a_limit_breach():
    breached = healthy(
        amount=1_000_000_000,
        existing_total=money(9_000_000_000),
        caps=LendingCaps(single_borrower=5_000_000_000),
    )
    assert "GROUP_LIMIT_BREACH" in flags(breached)


def test_authority_names_only_the_top_rung_crossed():
    """A ladder, not a checklist.

    Saying a 25bn request exceeds branch authority adds nothing once you know it
    exceeds HQ's, and an analyst reading two flags would look for two problems.
    """
    branch = flags(healthy(amount=7_000_000_000))
    assert branch == {"AMOUNT_ABOVE_BRANCH_AUTHORITY"}

    hq = flags(healthy(amount=25_000_000_000))
    assert hq == {"AMOUNT_ABOVE_HQ_AUTHORITY"}


def test_thresholds_are_not_hard_coded():
    """Every number `check_policy` reads comes from the config, so a test can
    move one. If this fails, a threshold crept back into Python."""
    c = healthy(years_in_business=10.0)
    assert "STARTUP_TRACK" not in flags(c)

    from agents.tools.policy import POLICY_CONFIG_PATH
    from agents.utils import load_config

    cfg = load_config(POLICY_CONFIG_PATH)
    cfg["thresholds"]["startup_years"]["value"] = 20
    collateral_layer, limit = assess(c)
    derived = Derived(fin=derive_fin(c), collateral=collateral_layer, limit=limit)
    assert "STARTUP_TRACK" in {f.name for f in check_policy(c, derived, cfg)}


# --- R-50 series: HITL routing ------------------------------------------------
# One test per rule, each firing it alone, plus the two cases that are easy to
# get wrong: the ordering (first match owns the queue) and the clean case, which
# still reaches an analyst because INV-1 closes the automatic path.

def routed(c, **kw):
    """One case through the real router, with the real config."""
    collateral_layer, limit = assess(c)
    derived = Derived(fin=derive_fin(c), collateral=collateral_layer, limit=limit)
    return route(c, derived, **kw)


def rules(reasons: list[str]) -> list[str]:
    return [reason.split(":", 1)[0] for reason in reasons]


def test_a_clean_case_still_reaches_an_analyst():
    """R-56. The automatic path is closed, so nothing is approved by falling through."""
    queue, reasons = routed(healthy())
    assert queue == "analyst"
    assert rules(reasons) == ["R-56"]


def test_an_amount_over_branch_authority_goes_up_the_ladder():
    queue, reasons = routed(healthy(amount=6_000_000_000))
    assert queue == "hq"
    assert "R-51" in rules(reasons)


def test_the_first_match_owns_the_queue():
    """R-51 before R-52: a large loan with a poor grade is the ladder's, not an analyst's."""
    queue, reasons = routed(healthy(amount=6_000_000_000, corp_grade="BB"))
    assert queue == "hq"
    assert rules(reasons)[:2] == ["R-51", "R-52"]


def test_a_grade_at_the_cutoff_routes_to_an_analyst():
    queue, reasons = routed(healthy(corp_grade="BB"))
    assert queue == "analyst"
    assert "R-52" in rules(reasons)


def test_low_confidence_routes_to_an_analyst():
    queue, reasons = routed(healthy(), confidences=[0.9, 0.4])
    assert queue == "analyst"
    assert "R-53" in rules(reasons)


def test_an_unresolved_confidence_is_not_a_high_one():
    """A score that could not be computed fails R-53 like a low one."""
    _, reasons = routed(healthy(), confidences=[None])
    assert "R-53" in rules(reasons)


def test_a_failed_invariant_routes_but_a_skipped_one_does_not():
    """R-54. A missing line is an absence, not a broken invariant."""
    failed = [Evidence(name="FY2025:balance", status="fail", detail="자산 != 부채 + 자본")]
    skipped = [Evidence(name="FY2025:balance", status="skip", detail="no total assets")]
    assert "R-54" in rules(routed(healthy(), violations=failed)[1])
    assert "R-54" not in rules(routed(healthy(), violations=skipped)[1])
