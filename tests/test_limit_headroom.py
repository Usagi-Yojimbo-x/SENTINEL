"""V-27 limit.headroom — caps − (기존 여신 + 계열 여신 + 신청금액).

Two caps, and the answer is the binding one. Pure arithmetic over a hand-built
`CreditCase`: no filing, no DART, no model call.
"""

import pytest

from agents.ratios import limit_headroom, recognized_value
from agents.schema import BANK_POLICY_SOURCE, LendingCaps
from tests.cases import case, collateral, money

# Case2's real figures, so the worked example matches the live pipeline.
EXISTING = 146_378_527_514
GROUP = 145_000_000_000
AMOUNT = 1_200_000_000


def loaded(caps: LendingCaps, group: int | None = GROUP, existing: int | None = EXISTING):
    return case(
        amount=AMOUNT,
        existing_total=money(existing) if existing is not None else None,
        group_total=money(group) if group is not None else None,
        caps=caps,
    )


def test_returns_the_binding_cap():
    """Group is tighter here, so group is the answer — not the average, not the first."""
    result = limit_headroom(
        loaded(LendingCaps(single_borrower=200_000_000_000, group=300_000_000_000))
    )
    assert result.value == pytest.approx(7_421_472_486.00)
    assert result.reason is None
    assert result.policy == BANK_POLICY_SOURCE

    # Both caps are on the record even though only one binds: a reader who sees
    # 7.4bn without the 52.4bn cannot tell which limit is doing the work.
    by_cap = {c.cap: c for c in result.components}
    assert by_cap["single_borrower"].headroom == pytest.approx(52_421_472_486.00)
    assert by_cap["group"].headroom == pytest.approx(7_421_472_486.00)


def test_group_total_is_added_to_the_borrowers_own():
    """계열 여신 excludes this borrower, so the group cap sees both."""
    result = limit_headroom(loaded(LendingCaps(group=300_000_000_000)))
    group = next(c for c in result.components if c.cap == "group")
    assert group.committed == EXISTING + GROUP + AMOUNT


def test_a_breach_is_returned_signed_not_abstained():
    """R-31 reads `headroom < 0`, so a breach has to survive as a number."""
    result = limit_headroom(loaded(LendingCaps(single_borrower=100_000_000_000)))
    assert result.value == pytest.approx(-47_578_527_514.00)
    assert result.reason is None


def test_one_cap_entered_uses_that_cap():
    result = limit_headroom(loaded(LendingCaps(single_borrower=200_000_000_000)))
    assert result.value == pytest.approx(52_421_472_486.00)
    missing = next(c for c in result.components if c.cap == "group")
    assert missing.headroom is None and "여신한도" in missing.reason


def test_no_caps_abstains_with_both_reasons():
    result = limit_headroom(loaded(LendingCaps()))
    assert result.value is None
    assert "no evaluable lending limit (여신한도)" in result.reason
    assert len(result.components) == 2
    assert all(c.reason for c in result.components)


def test_missing_existing_total_abstains():
    """`total_exposure` returning null means it could not be computed.

    That is not the same as the borrower having no debt, so it must not be read
    as zero — which would overstate the headroom.
    """
    result = limit_headroom(
        loaded(LendingCaps(single_borrower=200_000_000_000), existing=None)
    )
    assert result.value is None
    assert all(c.headroom is None for c in result.components)


def test_blank_group_total_counts_as_no_affiliates():
    """The opposite null: the form says leave it blank when there is no 계열.

    Blank is a fact there, not a gap, so the group cap still evaluates.
    """
    result = limit_headroom(
        loaded(LendingCaps(group=300_000_000_000), group=None)
    )
    group = next(c for c in result.components if c.cap == "group")
    assert group.committed == EXISTING + AMOUNT
    assert result.value == pytest.approx(300_000_000_000 - EXISTING - AMOUNT)


def test_unrecognised_unit_abstains():
    result = limit_headroom(
        case(
            amount=AMOUNT,
            existing_total=money(146_378, "억원"),
            caps=LendingCaps(single_borrower=200_000_000_000),
        )
    )
    assert result.value is None
    assert "단위" in result.reason


def test_caps_reject_a_negative_limit():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        LendingCaps(single_borrower=-1)



def test_senior_liens_are_deducted_after_the_ratio():
    """V-26 = 감정평가액 × 담보인정비율 − 선순위채권, in that order.

    Order matters and the two readings differ by a lot. A 4.5bn asset at 0.7
    behind a 1.5bn prior claim (선순위채권) recognizes 1.65bn this way and 2.1bn
    the other — haircutting the lien alongside the asset would credit the bank
    with collateral a senior lender is first in line for.
    """
    result = recognized_value(
        case(collateral("부동산", money(4_500_000_000), 0.7,
                        senior_liens=1_500_000_000))
    )
    assert result.value == pytest.approx(1_650_000_000.00)
    assert result.components[0].senior_liens == 1_500_000_000


def test_liens_larger_than_the_recognized_value_floor_at_zero():
    """A type pledged behind bigger liens contributes nothing, never a negative.

    A negative component would net against another type's collateral, and no
    lien reaches across assets like that.
    """
    result = recognized_value(
        case(collateral("부동산", money(1_000_000_000), 0.7,
                        senior_liens=5_000_000_000))
    )
    assert result.value == pytest.approx(0.0)


def test_no_lien_is_the_default_and_changes_nothing():
    """The field defaults to zero, so every existing case keeps its answer."""
    result = recognized_value(case(collateral("부동산", money(1_000_000_000), 0.7)))
    assert result.value == pytest.approx(700_000_000.00)
