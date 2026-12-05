"""V-30 agents[i].confidence, and INV-3's rationale requirement.

The test this module exists for is `test_a_correct_abstention_keeps_confidence`:
a 자본잠식 company makes `debt_ratio` abstain, and that is the pipeline working,
not failing. Everything else guards the edges around it.
"""

import pytest

from agents.confidence import processing_confidence, risk_confidence
from agents.tools.ratios import derive_fin, derive_risk
from tests.cases import balance_sheet, case, money, statement

# --- credit_eval -------------------------------------------------------------


def test_a_correct_abstention_keeps_confidence():
    """자본잠식 makes 부채비율 undefined. That is a correct answer, not a failure.

    Scoring it as a miss would read 5/6 = 0.83, fall under the manuscript's
    confidence_min of 0.85, and route a working pipeline to a human under R-53.
    """
    eroded = case(
        statements=[
            statement(2025, balance_sheet=balance_sheet(
                2025, total_equity=money(-40, fy=2025), total_liabilities=money(140, fy=2025)
            ))
        ]
    )
    fin = derive_fin(eroded)
    assert fin.debt_ratio.value is None
    assert fin.debt_ratio.cause == "domain"

    # Scored by the processing agent now: stage 2 belongs to it, so its L2
    # resolution is a factor of `confidence.processing` rather than its own.
    report = processing_confidence(eroded, fin)
    debt = next(e for e in report.rationale if e.name == "fin.debt_ratio")
    assert debt.status == "pass"
    assert "자본잠식" in debt.detail


def test_a_missing_input_does_lower_confidence():
    """The other kind of abstention — no statements at all — is a real miss."""
    empty = case()
    report = processing_confidence(empty, derive_fin(empty))
    assert report.confidence < 1.0
    assert any(e.status == "fail" for e in report.rationale)
    trend = next(e for e in report.rationale if e.name == "fin.revenue_trend")
    assert trend.status == "fail"


def test_every_variable_appears_in_the_rationale():
    """INV-3: the evidence has to account for the whole output, not a sample.

    Split across the two agents now — four L2 variables in processing's
    rationale and two L4 in risk's — because each scores what it produced.
    """
    loaded = case(statements=[statement(2025)])
    fin_report = processing_confidence(loaded, derive_fin(loaded))
    assert sum(1 for e in fin_report.rationale if e.name.startswith("fin.")) == 4

    risk_report = risk_confidence(*derive_risk(loaded))
    assert len(risk_report.rationale) == 2  # collateral + limit


# --- processing --------------------------------------------------------------


def test_clean_statements_score_a_full_rule_check():
    report = processing_confidence(case(statements=[statement(2025)]))
    assert report.factors["rule_check"] == pytest.approx(1.0)
    assert report.confidence == pytest.approx(report.factors["extraction"])


def test_a_failing_identity_lowers_the_rule_check():
    """자산 ≠ 부채 + 자본 is the check that catches a misread sign or column."""
    broken = case(
        statements=[
            statement(2025, balance_sheet=balance_sheet(
                2025, total_equity=money(999, fy=2025)
            ))
        ]
    )
    report = processing_confidence(broken)
    assert report.factors["rule_check"] < 1.0
    assert any(e.status == "fail" for e in report.rationale)


def test_a_skipped_identity_does_not_lower_the_rule_check():
    """A skip means unevaluable, not false (§9), so it leaves the denominator.

    Dropping `noncurrent_assets` makes assets_split unevaluable while the other
    two identities still hold — the pass rate must stay 1.0.
    """
    partial = case(
        statements=[
            statement(2025, balance_sheet=balance_sheet(
                2025, noncurrent_assets=None
            ))
        ]
    )
    report = processing_confidence(partial)
    assert report.factors["rule_check"] == pytest.approx(1.0)
    assert any(e.status == "skip" for e in report.rationale)


def test_extraction_factor_tracks_populated_fields():
    """Two null line items out of twenty is a 0.9 extraction score."""
    thin = case(
        statements=[
            statement(2025, balance_sheet=balance_sheet(
                2025, cash=None, inventory=None
            ))
        ]
    )
    report = processing_confidence(thin)
    assert report.factors["extraction"] == pytest.approx(18 / 20)


def test_no_statements_abstains_rather_than_scoring_zero():
    """0.0 asserts 'certainly wrong'; the truth here is 'unknown'."""
    report = processing_confidence(case())
    assert report.confidence is None
    assert report.reason
    assert report.factors == {}


def test_absent_notes_are_evidence_but_not_a_factor():
    """A company can legitimately have no guarantees — do not score that down."""
    report = processing_confidence(case(statements=[statement(2025)]))
    guarantee = next(e for e in report.rationale if e.name == "notes:guarantee")
    assert guarantee.status == "skip"
    assert set(report.factors) == {"rule_check", "extraction"}


def test_confidence_is_the_product_of_its_factors():
    report = processing_confidence(
        case(statements=[statement(2025, balance_sheet=balance_sheet(2025, cash=None))])
    )
    product = 1.0
    for value in report.factors.values():
        product *= value
    assert report.confidence == pytest.approx(round(product, 4))


# --- INV-3 (R4) runtime enforcement in graph.py ------------------------------


def test_graph_confidence_rejects_score_without_rationale(monkeypatch):
    """R4 must be enforced at runtime inside the live graph node, not only orchestrator.py."""
    from pathlib import Path
    from agents import graph
    from agents.confidence import AgentConfidence
    from agents.schema import Derived

    loaded = case(statements=[statement(2025)])
    fin = derive_fin(loaded)
    collateral, limit = derive_risk(loaded)
    state = graph.CaseState(
        case_dir=Path("."),
        case=loaded,
        fin=fin,
        derived=Derived(fin=fin, collateral=collateral, limit=limit),
    )

    monkeypatch.setattr(
        graph,
        "processing_confidence",
        lambda *a, **kw: AgentConfidence(agent="processing", confidence=0.9, rationale=[]),
    )
    with pytest.raises(ValueError, match="INV-3: processing.*no rationale"):
        graph.confidence(state)


def test_graph_confidence_rejects_empty_score_without_reason(monkeypatch):
    """A null confidence with no stated reason must also halt the graph run."""
    from pathlib import Path
    from agents import graph
    from agents.confidence import AgentConfidence
    from agents.schema import Derived

    loaded = case(statements=[statement(2025)])
    fin = derive_fin(loaded)
    collateral, limit = derive_risk(loaded)
    state = graph.CaseState(
        case_dir=Path("."),
        case=loaded,
        fin=fin,
        derived=Derived(fin=fin, collateral=collateral, limit=limit),
    )

    monkeypatch.setattr(
        graph,
        "risk_confidence",
        lambda *a, **kw: AgentConfidence(agent="risk", confidence=None, reason=None),
    )
    with pytest.raises(ValueError, match="INV-3: risk.*no reason"):
        graph.confidence(state)
