"""The intake checks: the tenor filter (TBD-E03) and the industry (업종) screen.

Every tenor assertion is a boundary. A cap is only wrong at its edge: a rule
that fails 120 months and one that fails 121 look identical on every other
input, and the difference is a ten-year facility declined for being ten years
long.

**No test here may call a model.** `screen_industry` bills on a cache miss, so
every test that reaches it either supplies the chain's answer directly or
asserts the chain was never built — and the cache directory is redirected into
`tmp_path` so a test run can neither read nor write the real one.
"""

from typing import get_args

import pytest

from agents.tools import industry
from agents.tools.filtering import TENOR_MAX_MONTHS, check_tenor
from agents.confidence import citation_evidence
from agents.schema import PURPOSE, IndustryScreen
from tests.cases import case


def status(purpose: str, months: int) -> str:
    return check_tenor(case(purpose=purpose, tenor_months=months)).status


def detail(purpose: str, months: int) -> str:
    return check_tenor(case(purpose=purpose, tenor_months=months)).detail


def test_every_purpose_has_a_cap():
    """`check_tenor` indexes the table directly rather than using `.get`.

    That is deliberate: a purpose added to the enum with no cap behind it should
    raise here, in a test, instead of quietly passing every tenor in production.
    """
    assert set(get_args(PURPOSE)) == set(TENOR_MAX_MONTHS)


@pytest.mark.parametrize("months, expected", [(1, "pass"), (12, "pass"), (13, "fail")])
def test_revolving_caps_at_one_year(months, expected):
    assert status("Working Capital Revolving", months) == expected


@pytest.mark.parametrize(
    "months, expected", [(36, "pass"), (37, "fail"), (60, "fail"), (61, "fail")]
)
def test_amortising_caps_at_three_years(months, expected):
    assert status("Working Capital Amortising", months) == expected


def test_the_justification_band_says_what_would_lift_it():
    """37–60 months fails differently from 61+.

    Both are failures, and collapsing them would lose the only thing an analyst
    can act on: one is a term the bank writes with a written justification, the
    other is a term it does not write.
    """
    band = detail("Working Capital Amortising", 48)
    over = detail("Working Capital Amortising", 72)
    assert "justification" in band
    assert "60-month ceiling" in over


def test_the_two_working_capital_caps_differ():
    """The split is the whole reason the enum has three members.

    24 months is inside the amortising cap and twice the revolving one. If both
    purposes answered alike, the distinction would be decoration.
    """
    assert status("Working Capital Amortising", 24) == "pass"
    assert status("Working Capital Revolving", 24) == "fail"


@pytest.mark.parametrize("months, expected", [(120, "pass"), (121, "fail")])
def test_facility_caps_at_ten_years(months, expected):
    assert status("Facility", months) == expected


def test_the_processing_agent_composes_both_stage_3_tools():
    """Stage 3 has two halves and the agent runs both.

    `_finish` is where they are composed — the tools themselves know nothing
    about each other, which is what makes them tools. No `business_purpose` on
    this case, so the screen skips without building a chain and the test stays
    free.
    """
    from agents.processing_agent import _finish

    out = _finish(case(purpose="Facility", tenor_months=60), None)
    assert [f.name for f in out.findings] == ["tenor_max", "industry"]
    assert out.findings[0].status == "pass"
    assert out.findings[1].status == "skip"
    assert out.screen is None
    # Stage 2 rides along: the same agent owns it.
    assert out.fin.debt_ratio is not None


# --- the industry (업종) screen -----------------------------------------------

# 에이유씨's real pair: DART has it registered 68211, residential property
# management (주거용 부동산 관리업), and its own FY2025 filing says it develops
# and sells real estate. Used throughout because a screen keyed on the code
# alone gets this case wrong, and it is the only watch-list case in the repo.
PURPOSE_TEXT = (
    '주식회사 에이유씨(이하 "당사")는 1993년 12월 6일에 설립되었으며, 부동산 '
    "분양대행업, 부동산개발 및 매매, 임대업을 주요 사업으로 영위하고 있습니다."
)


class FakeChain:
    """Stands in for the model. Records what it was asked, answers what it was told."""

    def __init__(self, answer: IndustryScreen):
        self.answer = answer
        self.calls: list[dict] = []

    def invoke(self, payload: dict) -> IndustryScreen:
        self.calls.append(payload)
        return self.answer


@pytest.fixture
def screen(monkeypatch, tmp_path):
    """Run `screen_industry` against a canned judgement, never a real one.

    Redirects the cache into `tmp_path` as well as the chain: an answer written
    under a test's key would otherwise land in `cache/llm/industry/` and be
    served to a real run as though it had been paid for.
    """
    monkeypatch.setattr(industry, "INDUSTRY_CACHE_DIR", tmp_path / "industry")

    def run(answer: IndustryScreen, **kwargs):
        chain = FakeChain(answer)
        monkeypatch.setattr(industry, "_chain", lambda *a, **k: chain)
        evidence, judged = industry.screen_industry(
            case(business_purpose=PURPOSE_TEXT, **kwargs)
        )
        return evidence, judged, chain

    return run


def judged(tier, category, evidence=PURPOSE_TEXT, source="business_purpose"):
    return IndustryScreen(
        tier=tier, category=category, evidence=evidence,
        rationale="test", source=source,
    )


def test_no_business_purpose_skips_without_calling(monkeypatch, tmp_path):
    """The check that protects the budget.

    A filing that states no business purpose leaves the registered industry code
    (업종코드) as the only input, and that code is a registration record — 에이유씨
    is 68211, property management, and develops real estate. Screening on it
    alone would be a judgement with nothing behind it, and it would bill for one.
    """
    monkeypatch.setattr(industry, "INDUSTRY_CACHE_DIR", tmp_path / "industry")

    def explode(*args, **kwargs):
        raise AssertionError("built a chain with no text to screen — this bills")

    monkeypatch.setattr(industry, "_chain", explode)

    evidence, judgement = industry.screen_industry(case())
    assert evidence.status == "skip"
    assert judgement is None
    assert "업종코드" in evidence.detail


def test_a_blank_business_purpose_is_the_same_as_none(monkeypatch, tmp_path):
    """Whitespace is not a business purpose, and must not buy a model call."""
    monkeypatch.setattr(industry, "INDUSTRY_CACHE_DIR", tmp_path / "industry")
    monkeypatch.setattr(industry, "_chain",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("billed on blank text")),
    )
    evidence, _ = industry.screen_industry(case(business_purpose="   \n  "))
    assert evidence.status == "skip"


@pytest.mark.parametrize(
    "tier, category, expected",
    [
        ("restricted", "virtual-asset trading", "fail"),
        ("watch", "retail property development", "warn"),
        ("clear", None, "pass"),
    ],
)
def test_a_tier_becomes_a_status(screen, tier, category, expected):
    """The three tiers, and the one that is not a failure.

    `warn` exists because the bank permits a watch-list sector. Reporting it as
    `fail` would be a decline the bank did not make.
    """
    evidence, _, _ = screen(judged(tier, category))
    assert evidence.status == expected


def test_a_watch_tier_names_the_reduced_advance_rate(screen):
    """A watch tier carries the bank's condition, not just the category.

    "Permitted with elevated review and reduced advance rates" is the whole
    difference between `warn` and `pass`, so a finding that named the sector and
    dropped the condition would read as a note rather than a term of approval.

    What it deliberately does *not* say is that the reduction is unapplied —
    that is a standing design decision (§13, and `TIER_STATUS`), not a fact about
    this case, so it is not restated per finding.
    """
    evidence, _, _ = screen(judged("watch", "retail property development"))
    assert "reduced advance rate" in evidence.detail
    assert "elevated review" in evidence.detail


def test_the_detail_names_which_source_decided(screen):
    """Case2's real disagreement, and the reason the screen reads two inputs.

    A reader seeing "watch" needs to know it came from the company's own words
    and not from 68211, because that is the fact an analyst can act on.
    """
    evidence, _, _ = screen(
        judged("watch", "retail property development"), industry_code="68211"
    )
    assert "the filing's own words" in evidence.detail
    assert "68211" in evidence.detail


def test_a_code_decided_screen_says_so(screen):
    evidence, _, _ = screen(
        judged("watch", "construction", source="industry_code"), industry_code="41"
    )
    assert "업종코드" in evidence.detail
    assert "the filing's own words" not in evidence.detail


def test_the_model_is_shown_both_inputs(screen):
    """The code goes to the model too — untrusted, but not withheld."""
    _, _, chain = screen(judged("clear", None), industry_code="46315")
    assert chain.calls[0]["industry_code"] == "46315"
    assert chain.calls[0]["business_purpose"] == PURPOSE_TEXT


def test_a_second_call_is_served_from_cache(screen, monkeypatch, tmp_path):
    """One case, one bill. The second run must not reach the chain."""
    monkeypatch.setattr(industry, "INDUSTRY_CACHE_DIR", tmp_path / "industry")
    chain = FakeChain(judged("clear", None))
    monkeypatch.setattr(industry, "_chain", lambda *a, **k: chain)

    for _ in range(2):
        industry.screen_industry(case(business_purpose=PURPOSE_TEXT))
    assert len(chain.calls) == 1


def test_a_fabricated_quote_is_caught(screen):
    """The one failure a model has here that a lookup table does not.

    `evidence` claims to be a span of the text the model was given. A quote that
    is not in the source is an invented judgement, and it is the only part of a
    tier that can be checked mechanically — so it is what V-30 measures.
    """
    _, judgement, _ = screen(judged("restricted", "gambling", evidence="카지노 운영"))
    cited = citation_evidence(judgement, PURPOSE_TEXT)
    assert cited.status == "fail"
    assert "does not appear" in cited.detail


def test_a_real_quote_scores(screen):
    _, judgement, _ = screen(
        judged("watch", "retail property development", evidence="부동산개발 및 매매")
    )
    assert citation_evidence(judgement, PURPOSE_TEXT).status == "pass"


def test_a_quote_survives_rewrapping():
    """A filing wraps this sentence across lines; a model's copy will not.

    Comparing raw would fail an honest quote, which would make the check fire on
    every case and separate nothing.
    """
    judgement = judged("watch", "construction", evidence="부동산개발\n및  매매")
    assert citation_evidence(judgement, PURPOSE_TEXT).status == "pass"
