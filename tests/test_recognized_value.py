"""V-26 collateral.recognized_value — Σ 감정평가액 × 담보인정비율, by 종류.

Pure arithmetic over a hand-built `CreditCase`: no filing, no DART, no model
call, no cache. The cases here are the ones the live data cannot reach today —
two rows of one 종류, a missing ratio, an unrecognised 단위 — which is exactly
why they need a test rather than a run of the pipeline.
"""

import pytest

from agents.tools.ratios import recognized_value
from agents.schema import BANK_POLICY_SOURCE
from tests.cases import case, collateral as row, money as appraisal


def test_multiplies_appraisal_by_ratio():
    result = recognized_value(case(row("부동산", appraisal(5_200_000_000), 0.70)))
    assert result.value == pytest.approx(3_640_000_000.00)
    assert result.reason is None
    assert result.policy == BANK_POLICY_SOURCE


def test_sums_across_kinds():
    result = recognized_value(
        case(
            row("부동산", appraisal(5_200_000_000), 0.70),
            row("주식", appraisal(175_000_000_000), 0.50),
        )
    )
    assert result.value == pytest.approx(91_140_000_000.00)


def test_two_rows_of_one_kind_count_the_appraisal_once():
    """The double-count guard, and the reason V-26 sums by 종류.

    `process` broadcasts one 감정평가서 figure onto every row of a class, so two
    부동산 rows carry the same appraisal. A row-wise sum would return 7.28bn.
    """
    result = recognized_value(
        case(
            row("부동산", appraisal(5_200_000_000), 0.70),
            row("부동산", appraisal(5_200_000_000), 0.70),
        )
    )
    assert result.value == pytest.approx(3_640_000_000.00)
    assert len(result.components) == 1


def test_missing_ratio_abstains_the_whole_total():
    """A 종류 the bank priced no ratio for cannot silently contribute zero.

    Zero would understate 담보인정가액 with nothing on the output to say why.
    """
    result = recognized_value(
        case(
            row("부동산", appraisal(5_200_000_000), 0.70),
            row("주식", appraisal(175_000_000_000), None),
        )
    )
    assert result.value is None
    assert "담보인정비율" in result.reason
    # The working survives the abstention — otherwise a reader cannot tell a
    # missing policy from a missing appraisal.
    assert any(c.recognized == pytest.approx(3_640_000_000.00) for c in result.components)


def test_missing_appraisal_is_excluded_not_fatal():
    """No 감정평가액 is an absence, not an abstention: the others still add up."""
    result = recognized_value(
        case(
            row("부동산", appraisal(5_200_000_000), 0.70),
            row("주식", None, 0.50),
        )
    )
    assert result.value == pytest.approx(3_640_000_000.00)
    stock = next(c for c in result.components if c.kind == "주식")
    assert stock.recognized is None
    assert "감정평가액" in stock.reason


def test_unrecognised_unit_abstains_the_whole_total():
    """Dropping the component would understate the total and fabricate a finding."""
    result = recognized_value(
        case(row("부동산", appraisal(5_200_000, "억원"), 0.70))
    )
    assert result.value is None
    assert "단위" in result.reason


def test_conflicting_appraisals_for_one_kind_abstain():
    """Unreachable while appraisals are keyed by 종류; reachable if they go per-row."""
    result = recognized_value(
        case(
            row("부동산", appraisal(5_200_000_000), 0.70),
            row("부동산", appraisal(1_600_000_000), 0.70),
        )
    )
    assert result.value is None
    assert "conflicting" in result.reason


def test_no_collateral_abstains():
    result = recognized_value(case())
    assert result.value is None
    assert result.reason == "no collateral rows on the case"


def test_ratio_is_a_fraction_not_a_percent():
    """0.70 means 70%. A ratio above 1.0 is rejected by the contract, not scaled."""
    from pydantic import ValidationError

    from agents.schema import RecognitionRatio

    assert RecognitionRatio(kind="부동산", ratio=0.70).ratio == 0.70
    with pytest.raises(ValidationError):
        RecognitionRatio(kind="부동산", ratio=70)
