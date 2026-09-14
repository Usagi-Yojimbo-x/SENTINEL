"""Pydantic models for a credit case: what the documents say, what the applicant
asked for, and what a credit bureau reports."""

from typing import Literal
from pydantic import BaseModel, Field

# Korean filings print dates as "2026 년 7 월 20 일". Without an explicit format
# the model echoes whatever the page shows, so the same document yields ISO one
# run and the Korean form the next. Every date field pins the format.
DATE_FORMAT = "Date in YYYY-MM-DD format, e.g. 2026-07-20."


class LineItem(BaseModel):
    value: int
    unit: str
    source: str  # document the value was read from
    page: str
    fy: int | None


class BalanceSheet(BaseModel):
    total_assets: LineItem | None  # 자산총계
    current_assets: LineItem | None  # 유동자산
    noncurrent_assets: LineItem | None  # 비유동자산
    total_liabilities: LineItem | None  # 부채총계
    current_liabilities: LineItem | None  # 유동부채
    noncurrent_liabilities: LineItem | None  # 비유동부채
    total_equity: LineItem | None  # 자본총계
    cash: LineItem | None  # 현금및현금성자산
    trade_receivables: LineItem | None  # 매출채권
    inventory: LineItem | None  # 재고자산
    short_term_borrowings: LineItem | None  # 단기차입금
    trade_payables: LineItem | None


class IncomeStatement(BaseModel):
    revenue: LineItem | None  # 매출액
    cost_of_sales: LineItem | None  # 매출원가
    gross_profit: LineItem | None  # 매출총이익
    sga: LineItem | None  # 판매비와관리비
    operating_income: LineItem | None  # 영업이익
    interest_expense: LineItem | None  # 이자비용
    pretax_income: LineItem | None  # 법인세차감전순이익
    net_income: LineItem | None  # 당기순이익


class StatementSet(BaseModel):
    """One fiscal year's statements, as printed in one column of the filing."""

    fy: int  # 2025 for 제10기 2025년 01월 01일부터 2025년 12월 31일까지
    balance_sheet: BalanceSheet
    income_statement: IncomeStatement


class Financials(BaseModel):
    """Statements from one filing.

    A 감사보고서 prints 당기 and 전기 side by side, so one document yields two
    years. Three years means merging two filings on `fy` — a list rather than a
    fy-keyed dict because structured output handles fixed keys far more reliably
    than dynamic ones.
    """

    statements: list[StatementSet]

    def by_fy(self) -> dict[int, StatementSet]:
        return {s.fy: s for s in self.statements}


class Guarantee(BaseModel):
    """One row of 주석: 제공받고 있는 담보와 지급보증."""

    provider: str  # 제공자, e.g. 신용보증기금
    kind: str  # 보증내역, e.g. 대출보증
    beneficiary: str | None  # 보증제공처, the lender the guarantee runs to
    amount: LineItem  # 보증금액


class GuaranteeLetter(BaseModel):
    """Guarantees the company receives — 주석 우발채무와 약정사항.

    The two booleans matter on their own: a 대표이사 personal guarantee ties the
    owner's credit to the company's, which is what 대표자신용도 in the bureau
    methodology is reading.
    """

    guarantees: list[Guarantee]
    total: LineItem | None  # 합계
    ceo_personal_guarantee: bool  # 대표이사 지급보증 or 연대보증 제공
    ceo_collateral: bool  # 대표이사 개인 자산이 담보로 제공
    note: str | None  # the surrounding prose, verbatim


class Exposure(BaseModel):
    """Interest-bearing debt outstanding."""

    short_term_borrowings: LineItem | None  # 단기차입금
    long_term_borrowings: LineItem | None  # 장기차입금
    current_portion_ltd: LineItem | None  # 유동성장기부채
    existing_total: LineItem | None  # sum of the above, as the filing reports it


class CollateralItem(BaseModel):
    """One row of 주석: 제공받고 있는 담보자산.

    `registered_amount` is 설정금액 — the encumbrance registered against the
    asset, which is what the filing prints. It is **not** an appraised value:
    neither filing carries 감정평가액 anywhere, so an appraisal has to come from
    a 감정평가서 and is attached later, outside extraction.
    """

    kind: str  # 종류, e.g. 부동산, 주식, 예금
    provider: str | None  # 제공자 / 설정권자
    registered_amount: LineItem | None  # 설정금액
    note: str | None  # 내용, verbatim


class Extracted(BaseModel):
    """Everything read out of one 감사보고서 — and nothing else.

    Held to what the credit case actually consumes. `corp_name` and
    `filing_date` are not display fields: the first resolves the company against
    DART, and the second orders filings when merging fiscal years, so a 정정
    supersedes the original.
    """

    corp_name: str  # 회사명 as printed, 주식회사 included
    filing_date: str = Field(description=DATE_FORMAT)
    financials: Financials
    guarantees: GuaranteeLetter | None
    # Not optional: a filing with no borrowings has an Exposure whose lines are
    # all null, which is a different statement from having no exposure section.
    exposure: Exposure
    collateral: list[CollateralItem]


class FilingNotes(BaseModel):
    """The 주석 half of a filing — what a model still has to read.

    `agents/dart_financials.py` takes the numbers straight out of the filing's
    own ACODE tags. The notes have none: 담보, 우발채무, and 지급보증 rows carry
    the sentinel 99999999999999, and `ceo_personal_guarantee` is a fact stated
    in a sentence rather than a cell. So the statements stop costing money and
    this is what is left to pay for.
    """

    guarantees: GuaranteeLetter | None
    collateral: list[CollateralItem]


class VatPeriod(BaseModel):
    """One tax period's (과세기간) declared revenue."""

    fy: int  # 제1기 and 제2기 of one year share an fy; callers sum on it
    revenue: LineItem  # 과세표준


# --- Case inputs no document provides ----------------------------------------
# The loan request comes from the applicant; the bureau figures come from KED /
# NICE, which are commercial APIs behind corporate contracts. Both are mocked so
# the pipeline runs end to end, but the shapes are what the real sources return.

# One value per tenor cap (`case_handling.TENOR_MAX_MONTHS`). Working capital
# splits because its two repayment structures carry different maximum tenors: a
# revolver is re-underwritten annually, an amortising term loan pays itself
# down. Folding them into one value would leave a 24-month request unjudgeable —
# inside one bound and twice the other.
PURPOSE = Literal[
    "Working Capital Revolving",
    "Working Capital Amortising",
    "Facility",
]

# policy/NICE디앤비_기업신용등급체계.pdf: AAA down to D, with ± notches applied
# to the six grades AA through CCC only.
CORP_GRADE = Literal[
    "AAA",
    "AA+", "AA", "AA-",
    "A+", "A", "A-",
    "BBB+", "BBB", "BBB-",
    "BB+", "BB", "BB-",
    "B+", "B", "B-",
    "CCC+", "CCC", "CCC-",
    "CC",
    "C",
    "D",
]


# How the loan is secured. Distinct from `PURPOSE`, which is what the money is
# for: a facility loan can be secured or guaranteed, and a working-capital line
# can be either too. Nothing reads this yet — the diagram makes it a stage-4
# input, where a guarantee and a mortgage back a very different advance rate.
LOAN_TYPE = Literal["unsecured", "collateral", "guarantee"]

# Whether this is new money or a renewal of a line the bank already carries.
# A rollover re-underwrites an existing facility rather than adding to exposure,
# so the two are not the same request even at identical amounts.
REQUEST_TYPE = Literal["new", "rollover"]


class Application(BaseModel):
    """The loan request. Applicant-supplied, not extracted from any document."""

    amount: int = Field(
        ge=0,
        description="Requested principal, in 원. Whole 원 — not 천원, not 백만원.",
        json_schema_extra={"code": "V-01", "path": "application.amount"},
    )
    purpose: PURPOSE = Field(
        description="Loan purpose (자금용도). Working Capital Revolving "
        "(운전자금 한도대출), Working Capital Amortising (운전자금 분할상환), or "
        "Facility (시설자금). Each carries its own maximum tenor.",
        json_schema_extra={"code": "V-02", "path": "application.purpose"},
    )
    tenor_months: int = Field(
        ge=1,
        description="Facility tenor, in months. 36 means three years.",
        json_schema_extra={"code": "V-03", "path": "application.tenor_months"},
    )
    # No V-code on either: the manuscript's L0 closes at V-18 and names neither.
    # Both are recorded because the bank's own stage diagram takes them as
    # inputs, and because a field the form collects but the schema drops is a
    # fact silently lost at intake.
    loan_type: LOAN_TYPE | None = Field(
        default=None,
        description="How the loan is secured — unsecured (무담보), collateral "
        "(담보), or guarantee (보증). Not the same as the purpose (자금용도): "
        "what the money is for and what backs it are independent.",
        json_schema_extra={"code": "—", "path": "application.loan_type"},
    )
    request_type: REQUEST_TYPE | None = Field(
        default=None,
        description="New money (신규) or a renewal of an existing line "
        "(기한연장). A rollover re-underwrites a facility the bank already "
        "carries rather than adding to exposure.",
        json_schema_extra={"code": "—", "path": "application.request_type"},
    )


class Delinquency(BaseModel):
    """One subject's delinquency record.

    Both fields are here because published criteria read both. Default is
    delinquency (연체) of 90 days or more (이크레더블 p1), or 3 months under the
    Basel II comprehensive definition (바젤2 포괄정의, NICE디앤비 p8), and
    이크레더블 p11 grades delinquency by amount crossed with duration: small
    short-term (소액단기, under 15백만원 and under 3 months), small long-term
    (소액장기), and large (고액, 15백만원 or more).
    """

    is_delinquent: bool = Field(
        description="Whether the subject is delinquent. The published default "
        "definition is 90일 이상 (이크레더블 p1) / 3개월 (바젤2 포괄정의, NICE디앤비 p8).",
    )
    max_overdue_days: int = Field(
        ge=0, description="Longest overdue period, in days. 0 when not delinquent."
    )
    overdue_amount: int = Field(
        ge=0,
        description="Amount currently overdue, in 원. 이크레더블 p11 bands it against "
        "duration: 소액단기 (15백만원 미만 & 3개월 미만), 소액장기, 고액 "
        "(15백만원 이상).",
    )


class CreditBureau(BaseModel):
    """A bureau inquiry response — mocked, but shaped like a real KED/NICE reply."""

    corp_grade: CORP_GRADE = Field(
        description="Corporate credit grade (기업신용등급). NICE디앤비's AAA–D "
        "ladder, 22 notches; the ± "
        "notch applies only to the six grades AA through CCC.",
        json_schema_extra={"code": "V-09", "path": "cb.corp_grade"},
    )
    corp_delinquency: Delinquency = Field(
        description="The company's own delinquency record.",
        json_schema_extra={"code": "V-10", "path": "cb.corp_delinquency"},
    )
    # The 1–10 등급 scale, not the 개인신용평점 that replaced it. NICE retired
    # 신용등급 for individuals in 2021 and the score is what a bureau returns
    # today — but the fixture set the pipeline is built against states grades,
    # and a contract that disagrees with its own test data is worse than one
    # using an older vocabulary. Converting on the way in would put the mapping
    # somewhere nobody looks; stating the scale here keeps it visible.
    #
    # Note the direction: **lower is better**, the opposite of `corp_grade`'s
    # letters and of the score this replaced. A 3 is good credit and an 8 is bad,
    # so any threshold on this field reads `>=`, never `<=`.
    ceo_grade: int = Field(
        ge=1,
        le=10,
        description="The CEO's personal credit grade (개인신용등급), 1–10. "
        "**Lower is better** — 1 is the best grade and 10 the worst, the reverse "
        "of a 개인신용평점. Not the 1–1000 score.",
        json_schema_extra={"code": "V-11", "path": "cb.ceo_grade"},
    )
    ceo_delinquency: Delinquency = Field(
        description="The CEO's personal delinquency record. A 대표이사's own credit is read "
        "alongside the company's.",
        json_schema_extra={"code": "V-12", "path": "cb.ceo_delinquency"},
    )


class TaxStatus(BaseModel):
    """National and local tax payment status (국세·지방세 납세 상태) — mocked.

    The real source is a national-tax clearance certificate (납세증명서) and a
    local-tax one (지방세납세증명서), which the applicant requests from Hometax
    (홈택스) and Wetax (위택스). Neither filing carries any arrears information:
    income-tax expense (법인세비용) in the notes (주석) is an expense line, not a
    payment status.
    """

    arrears_flag: bool = Field(
        description="Whether the company is in arrears (체납), from the tax clearance certificate (납세증명서). "
        "A company with no 증명서 is "
        "unknown, not compliant — do not default this to false.",
        json_schema_extra={"code": "V-13", "path": "tax.arrears_flag"},
    )
    arrears_amount: int = Field(
        ge=0, description="Amount in arrears, in 원. 0 when not 체납."
    )
    as_of: str = Field(
        description="Date the 납세증명서 was issued. " + DATE_FORMAT,
    )


class LendingCaps(BaseModel):
    """Lending limits (여신한도) — the bank's, not the borrower's numbers.

    A cap is a share of the *bank's* equity capital (자기자본) — the
    single-borrower limit of 은행법 제35조 — so it appears in no audit report
    (감사보고서) and the applicant does not know it. Entered on the form like the
    recognition ratio (담보인정비율) and stamped `BANK_POLICY_SOURCE` for the same
    reason: it is policy, not a fact about this borrower.

    Both are optional. A cap left blank abstains its own headroom rather than
    defaulting to something permissive — an unknown limit is not an infinite one.
    """

    single_borrower: int | None = Field(
        default=None,
        ge=0,
        description="동일인 여신한도, in 원 — the ceiling on this borrower alone. "
        "**A bank input**: a share of the bank's 자기자본, not anything the "
        "applicant states. Leave blank if unknown; V-27 then abstains this cap "
        "rather than assuming there is room. TBD-E12 is open, so nothing "
        "entered here is expert-confirmed.",
    )
    group: int | None = Field(
        default=None,
        ge=0,
        description="동일차주(계열) 여신한도, in 원 — the ceiling on the borrower "
        "and its 계열 together. **A bank input**, same basis as the "
        "single-borrower cap. Leave blank if unknown.",
    )


# --- The credit case ---------------------------------------------------------
# The credit-eval stage's input contract. Extraction models above hold only what
# a page physically prints; everything derived, fetched, or mocked is assembled
# around them here, so the model is never asked for a number no document has.


class CorpProfile(BaseModel):
    """기업개황 — DART's own record of a company. Free, and not an LLM call."""

    # Every field but `corp_name` is nullable because DART may not have run at
    # all: a case carrying `CaseInput.no_filing` has no company to resolve, and
    # these are precisely the values 기업개황 would have supplied. On the ordinary
    # path DART fills all of them, so None here reads as "not looked up", never
    # as "looked up and empty". Nothing downstream of `CreditCase` reads
    # `corp_code`, `ceo`, `address`, or `established_date` — `years_in_business`
    # is stored instead, so the date is not needed twice.
    corp_code: str | None = None  # DART's 8-digit key
    corp_name: str
    reg_number: str | None = None  # 사업자등록번호, hyphenated
    # DART's industry code (업종코드), verbatim. Its docs name no taxonomy and
    # state no length, and the width really does vary: 삼성전자 is "264", 이앤케이
    # "46315". The codes nest like KSIC (26 → 264, 46 → 463 → 46315), so a rule
    # keyed on an industry (업종) must compare a prefix — matching a whole
    # string against a 5-digit table
    # would silently miss every 3-digit company.
    industry_code: str | None = None
    established_date: str | None = Field(default=None, description=DATE_FORMAT)  # 설립일
    ceo: str | None = None
    address: str | None = None


class CaseCorp(CorpProfile):
    """A corp profile pinned to one evaluation date.

    `years_in_business` is stored rather than computed on read so a saved case
    stays reproducible — recomputing it against today would silently drift.
    `CreditCase.as_of` is the date it was measured from.
    """

    # Nullable for the same reason as its parent's fields: with no DART 설립일
    # there is nothing to measure from, and 0.0 would assert a company founded
    # today. V-06 abstains rather than guessing.
    years_in_business: float | None = None
    # The general-information section (일반사항 / 회사의 개요) of the filing,
    # verbatim — the sentence in which a company states what it actually does.
    # Carried on the case rather than re-read from the document so a saved
    # `CreditCase` can be re-screened without opening a filing, and so
    # `IndustryScreen.evidence` has something to be checked against.
    #
    # It is here because the industry code (업종코드) above is a registration
    # record and not a description: 에이유씨 is registered 68211, residential
    # property management (주거용 부동산 관리업), and its own filing says
    # 부동산개발 및 매매. The code is not wrong about 1993; it is wrong about the
    # borrower. None means no filing stated a purpose.
    business_purpose: str | None = None


class Collateral(CollateralItem):
    """A collateral row on the case: what the filing printed, plus an appraisal.

    Three authorities meet on one row. `registered_amount` is the registered
    amount (설정금액), which the filing prints; `appraised_value` is the
    appraised value (감정평가액), which an appraiser measured;
    `recognition_ratio` is the recognition ratio (담보인정비율), which the bank
    decided. Only the first came out of a document.
    """

    appraised_value: LineItem | None  # 감정평가액 — MOCKED, no document source
    # The recognition ratio (담보인정비율) — the bank's lending policy (여신
    # 정책), not a fact about the asset, so it is a bare fraction rather than a
    # LineItem: no document states it and there is no page to cite. V-26 reads
    # it; `DerivedTotal.policy` records where it came from. None means the bank
    # entered no ratio for this collateral type (종류), which abstains
    # V-26 rather than contributing zero.
    recognition_ratio: float | None = None
    # Prior claims (선순위채권) on this class of asset — from the form, like the
    # appraisal it is deducted from. Not on `CollateralItem`: a filing's 주석
    # prints 설정금액, never a lien ranking, so there is nothing to extract.
    senior_liens: int = 0


class CaseGuarantee(GuaranteeLetter):
    """A guarantee on the case, with the two facts a 보증서 carries and a 주석 does not.

    `GuaranteeLetter` is what the notes (주석) chain reads out of a filing: the
    guarantees a company already has. These two belong to the 보증서 attached to
    *this* application — a 신용보증기금 or 기술보증기금 letter backing the loan
    being applied for.

    A subclass rather than two more fields on the parent, and the reason is
    money: `GuaranteeLetter` is inside `Extracted` and `FilingNotes`, so its JSON
    schema is part of the cache key (`agents/utils.py`). Adding a field there
    would invalidate every paid extraction on disk. Same pattern, same reason, as
    `Collateral` over `CollateralItem` and `CaseExposure` over `Exposure`.
    """

    letter_verified: bool | None = Field(
        default=None,
        description="Whether the guarantee letter (보증서) has been confirmed "
        "with its issuer. None means nobody checked — not that it failed. "
        "Stage 1 verification owns this; nothing sets it yet.",
    )
    coverage_ratio: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="Share of the requested amount the guarantee covers "
        "(보증비율), as a fraction — 0.85 for an 85% 신용보증기금 letter.",
    )


class CaseFinancials(BaseModel):
    """fin.* — statements merged across filings, plus declared VAT revenue
    (부가세 신고매출)."""

    statements: list[StatementSet]  # newest fy first, up to 3
    vat_revenue: list[VatPeriod]  # empty until a VAT certificate (과세표준증명원) exists

    def by_fy(self) -> dict[int, StatementSet]:
        return {s.fy: s for s in self.statements}


class CaseExposure(Exposure):
    """Exposure with the group figure a single filing can't establish alone."""

    group_total: LineItem | None  # 계열 여신, excluding this borrower — MOCKED
    # Lending limits (여신한도) — the bank's, not this borrower's exposure. Ints
    # rather than LineItems for the same reason `Collateral.recognition_ratio`
    # is a bare float: no document states them and there is no page to cite.
    caps: LendingCaps = Field(default_factory=lambda: LendingCaps())


class CreditCase(BaseModel):
    """The credit-eval stage's input contract.

    Every field here is one the stage reads. A field that is `None` or `[]` means
    the source document does not exist for this case — not that it was skipped.
    """

    as_of: str = Field(description=DATE_FORMAT)
    application: Application
    corp: CaseCorp
    fin: CaseFinancials
    cb: CreditBureau
    tax: TaxStatus
    collateral: list[Collateral]
    guarantee: CaseGuarantee | None
    exposure: CaseExposure


# --- The industry screen: judged, not collected and not computed --------------
# The bank's restricted and watch lists are the one policy in this repo that a
# table cannot express. Most of what they name is not a sector: "unlicensed"
# lending is a licence, "speculative" acquisition is an intent, and a
# "sanctioned entity" is an identity — none of the three is a KSIC code, and a
# keyword list for them would either miss every case or fire on every licensed
# lender. So the lists live in a prompt (`agents/industry_config.yml`) and a
# model reads them against what the filing says the company does.

INDUSTRY_TIER = Literal["restricted", "watch", "clear"]


class IndustryScreen(BaseModel):
    """One judgement of an applicant's industry (업종) against the bank's lists.

    `evidence` is a span copied out of the text the model was given, not a
    summary of it, and that is the whole design. A quote either appears in the
    source or it does not, so `confidence.industry_confidence` can check the
    judgement without asking the model how sure it was — which INV-3 forbids
    ("NOT LLM self-report alone"). A screen nobody can check is a screen that
    cannot be caught being wrong.

    No `confidence` field, for the same reason `Rating` has none: it would be a
    model's self-assessment, and V-30 is computed from checks that can fail.
    """

    tier: INDUSTRY_TIER
    # The bank's own category, e.g. "retail property development". None when
    # `tier` is "clear" — being on no list is not a category.
    category: str | None
    evidence: str
    rationale: str
    # Which input carried the answer. Recorded because the two disagree and the
    # disagreement is the finding: an analyst reading "watch" needs to know
    # whether it came from the company's own words or from a code registered
    # decades ago.
    source: Literal["business_purpose", "industry_code"]


# --- L2 / L4: derived, not collected ------------------------------------------
# Everything above is collected — read off a document, fetched from DART, or
# mocked. Everything below is computed from it. The split is kept in the type
# system so nothing blurs what a filing said against what arithmetic concluded.
#
# Two layers live here. `DerivedFin` is L2, computed from the statements alone.
# `DerivedCollateral` is L4: V-26 multiplies an L0 appraisal by a bank policy
# ratio, so it reads further down the case than any L2 variable does. They share
# a fence because the contract is the same — nothing below was collected.


# Why a derived variable abstained. The distinction exists so V-30 can tell a
# pipeline that failed from one that correctly declined to answer.
CAUSE = Literal["input", "domain"] | None


class DerivedValue(BaseModel):
    """One derived variable, with the evidence for reading it.

    `fy` is not decoration. A revenue CAGR over two fiscal years is a one-year
    growth rate, and the only way a reader can tell it apart from a genuine
    three-year figure is by seeing which years went into it.
    """

    value: float | None
    fy: list[int]  # the fiscal years actually used, in the order used
    reason: str | None = None  # set only when value is None
    # Why `value` is None. `input` means an operand did not arrive — a real
    # quality signal, which V-30 reads. `domain` means the operands were sound
    # and the answer is genuinely undefined: capital erosion (자본잠식), no
    # interest expense, a single fiscal year. That is a *correct* result, so it
    # must not lower an agent's confidence. See agents/confidence.py.
    cause: CAUSE = None


class DerivedSeries(BaseModel):
    """A derived variable computed per fiscal year rather than once.

    `value` holds only the years that were evaluable; a year that was dropped
    appears in `skipped` with the reason it was dropped. Both are needed. A gap
    computed for one year out of three is not the same answer as one computed
    for all three, and a reader given only the years that worked cannot tell
    which of the two they are looking at.
    """

    value: dict[int, float] | None  # fy -> value, evaluable years only
    fy: list[int]  # the fiscal years actually evaluated, newest first
    reason: str | None = None  # set only when value is None
    # Why `value` is None. `input` means an operand did not arrive — a real
    # quality signal, which V-30 reads. `domain` means the operands were sound
    # and the answer is genuinely undefined: capital erosion (자본잠식), no
    # interest expense, a single fiscal year. That is a *correct* result, so it
    # must not lower an agent's confidence. See agents/confidence.py.
    cause: CAUSE = None
    # fy -> why that year has no value. A missing year is an abstention with a
    # cause, not an absence — same reasoning as the `skip` state in score.check.
    skipped: dict[int, str] = Field(default_factory=dict)
    # fy -> "input" | "domain", parallel to `skipped`. A separate dict rather
    # than a model so `skipped`'s shape — and everything that reads it — is
    # unchanged.
    skipped_cause: dict[int, str] = Field(default_factory=dict)


class RecognizedComponent(BaseModel):
    """One collateral type's (담보 종류) contribution to V-26 — or the reason it
    made none.

    A type excluded from the sum and a type that contributed zero are different
    facts, and the total alone cannot tell them apart. Same reasoning as
    `DerivedSeries.skipped`: an absence with a stated cause beats a silent one.
    """

    kind: str
    appraised_value: int | None  # 원, normalized — not the raw LineItem
    ratio: float | None  # the recognition ratio (담보인정비율) for this type
    senior_liens: int = 0  # 선순위채권 deducted from this type's recognized value
    # 감정평가액 × 담보인정비율 − 선순위채권, floored at zero. Kept alongside the
    # three operands rather than alone: a reader who sees 1.65bn against a 4.5bn
    # appraisal needs both the ratio and the lien to tell which one did the work.
    recognized: float | None
    reason: str | None = None  # set only when `recognized` is None
    cause: CAUSE = None


class DerivedTotal(DerivedValue):
    """A derived value summed over components, keeping the components.

    Subclasses `DerivedValue` rather than restating it so anything that reads
    `value` / `fy` / `reason` off a derived variable keeps working unchanged.

    `policy` is the point of the extra field. A `LineItem.source` names the
    document a number was read from; the ratios behind this total were read off
    no document — they are the bank's, entered on the form and marked as such.
    A number that rests on policy has to say whose policy.
    """

    policy: str | None = None  # where the ratios came from, e.g. BANK_POLICY_SOURCE
    components: list[RecognizedComponent] = Field(default_factory=list)


class HeadroomComponent(BaseModel):
    """One cap's headroom — or the reason it has none.

    Named per cap rather than folded into a single figure because a case can sit
    comfortably inside its single-borrower limit (동일인 한도) and still breach
    the affiliate-group limit (계열 한도). The
    binding cap is the answer; the other one is the evidence that it binds.
    """

    cap: str  # "single_borrower" | "group"
    limit: int | None  # 원, as the bank entered it
    committed: int | None  # 원, what counts against this cap
    headroom: float | None  # limit − committed; negative means breached
    reason: str | None = None  # set only when `headroom` is None
    cause: CAUSE = None


class DerivedBound(DerivedValue):
    """A derived value reduced from several bounds, keeping the bounds.

    Same shape of claim as `DerivedTotal` and for the same reason — the headline
    number is a reduction, and a reader who cannot see what went into it cannot
    tell a comfortable margin under one cap from a near-breach under another.
    Kept separate from `DerivedTotal` rather than generalised: that one is keyed
    by collateral type (종류) and multiplies, this one is keyed by cap and
    subtracts.
    """

    policy: str | None = None  # where the caps came from, e.g. BANK_POLICY_SOURCE
    components: list[HeadroomComponent] = Field(default_factory=list)


class DerivedFin(BaseModel):
    """Financial variables derived from `CreditCase.fin`. L2."""

    debt_ratio: DerivedValue  # V-21, 부채비율
    interest_coverage: DerivedValue  # V-22, 이자보상배율
    revenue_trend: DerivedValue  # V-23, 매출 CAGR
    vat_gap: DerivedSeries  # V-24, 부가세 신고매출 괴리율


class DerivedCollateral(BaseModel):
    """Collateral variables derived from `CreditCase.collateral`. L4."""

    recognized_value: DerivedTotal  # V-26, 담보인정가액


class DerivedLimit(BaseModel):
    """Limit variables derived from `CreditCase.exposure`. L4."""

    headroom: DerivedBound  # V-27, 여신한도 여유


class Derived(BaseModel):
    """Variables computed from a CreditCase. Nothing here was collected.

    One sub-model per layer. `orchestrator` iterates `model_fields` rather than
    naming them, so adding a layer here cannot silently print nothing.

    Every member of every sub-model must be `DerivedValue`-shaped. Both that
    print loop and `confidence.eval_confidence` dump a layer and index
    `value["reason"]` on each member, so a field that is not a derived value
    raises there rather than in this file.
    """

    fin: DerivedFin  # L2
    collateral: DerivedCollateral  # L4
    limit: DerivedLimit  # L4


# --- L3: rated, not computed --------------------------------------------------
# The bank's own obligor model owns this. Nothing here is derived from the
# variables above — the grade and the PD arrive from the CRS and are consumed as
# given (E10). Computing either from the ratios would be reimplementing a model
# that already exists, which INV-5 forbids.

# Internal obligor grade (내부 차주등급). A bank's own scale, distinct from any
# bureau's — 1 is best.
CRS_GRADE = Literal[
    "1", "2", "3", "4", "5", "6", "7", "8",
    "9", "10", "11", "12", "13", "14", "15",
]


class Rating(BaseModel):
    """V-25 — the CRS's obligor grade and default probability.

    Not the bureau's grade. `CreditBureau.corp_grade` is NICE D&B's AAA–D ladder
    read off a commercial report; this is the bank's internal obligor scale, a
    different judgement by a different owner. They are kept as separate types so
    a rule keyed on one cannot silently accept the other.

    `confidence` and `rationale` are deliberately absent: a CRS returns a grade,
    not a self-assessment of it. So are the reasons it gave. V-25 names
    `rating.grade` and `rating.pd` and nothing else, and E10 asks how the CRS's
    inputs map and who owns access — it does not say what the response contains.
    A field the manuscript does not specify would be interface surface invented
    on this side of a call that does not happen here.

    `as_of` is the one addition, and it is this repo's rather than the
    manuscript's: a fetched judgement with no date cannot be aged.
    """

    grade: CRS_GRADE = Field(
        description="Internal obligor grade (차주등급), 1–15. 1 is best. This is "
        "the bank's own scale, "
        "not NICE's AAA–D — do not enter a bureau grade here.",
        json_schema_extra={"code": "V-25", "path": "rating.grade"},
    )
    pd: float = Field(
        ge=0.0,
        le=1.0,
        description="Probability of default (부도확률) over a 12-month horizon, "
        "as a fraction: 0.0182 is "
        "1.82%. Not a percentage.",
        json_schema_extra={"code": "V-25", "path": "rating.pd"},
    )
    as_of: str = Field(description="Date the rating was retrieved. " + DATE_FORMAT)


# --- L0: the form ------------------------------------------------------------
# The input surface for everything no document answers. An audit report
# (감사보고서) supplies the statements and the notes (주석); DART supplies the
# company. Everything below comes from a system this project cannot reach —
# KED/NICE, Hometax/Wetax (홈택스/위택스), an appraisal report (감정평가서), the
# bank's own CRS — so a person enters it, and `source` says so downstream.
#
# Every field carries `description` (what the format is) and `json_schema_extra`
# (`code`, `path`), so `ui/form.py` renders its own help and cannot drift from
# this contract.

# What a mocked LineItem names as its origin, so a typed number is never mistaken
# for one read off a filing.
FORM_SOURCE = "form:case_input.json"

# A form value the *bank* supplies out of its own lending policy (여신 정책) —
# not stated by the
# applicant, and not measured by an appraiser. Both kinds arrive on the same
# case_input.json, so the filename alone cannot separate them and the source
# string has to.
BANK_POLICY_SOURCE = "form:case_input.json#bank_policy"


class Appraisal(BaseModel):
    """감정평가액 for one class of collateral, from a 감정평가서."""

    kind: str = Field(
        description="Class of collateral (담보 종류), matched against the 주석 "
        "table's 종류 column: "
        "부동산, 주식, 예금. A 종류 with no row here gets appraised_value: null.",
    )
    value: int = Field(
        ge=0,
        description="Appraised value (감정평가액), in 원. What the asset is worth — not "
        "설정금액, the encumbrance registered against it, which the filing prints "
        "and the pipeline reads for itself.",
    )
    senior_liens: int = Field(
        default=0,
        ge=0,
        description="Prior claims (선순위채권) already registered against this "
        "class of asset, in 원. Subtracted after the recognition ratio "
        "(담보인정비율) is applied — 유효담보가액 = 감정평가액 × 담보인정비율 − "
        "선순위채권 — because the ratio is a haircut on the asset's value and a "
        "prior lien is a claim on the proceeds, not a reason to value the asset "
        "differently. Zero means no prior claim, which is a statement, not a gap.",
    )


class GuaranteeInput(BaseModel):
    """A guarantee letter (보증서) attached to the application.

    Not the same object as the 주석's `GuaranteeLetter`, which lists guarantees
    the company already held at period end. This one backs the loan being
    applied for — typically 신용보증기금 (KODIT) or 기술보증기금 (KIBO) — so it is
    an application document like the 감정평가서, and sits on the form for the
    same reason: no filing carries it.

    `verified` is stage 1's, and stage 1 is not built (§13), so it stays None
    unless someone types it. None means nobody checked — never that it failed.
    """

    issuer: str = Field(
        description="Who issued the guarantee (보증기관) — 신용보증기금 (KODIT), "
        "기술보증기금 (KIBO), a bank, or a related company.",
    )
    kind: str = Field(
        default="대출보증",
        description="What is guaranteed (보증내역). A 보증기관 letter backing a "
        "loan is 대출보증; change it if the letter says otherwise.",
    )
    letter_id: str | None = Field(
        default=None,
        description="The letter's own number (보증서번호), as printed. The only "
        "thing that ties this record back to a document.",
    )
    amount: int = Field(
        ge=0,
        description="Guaranteed amount (보증금액), in 원. What the guarantor would "
        "pay — not the loan amount, and not the loan amount times the ratio "
        "unless the letter says so.",
    )
    coverage_ratio: float | None = Field(
        default=None, ge=0, le=1,
        description="Share of the loan the letter covers (보증비율), as a "
        "fraction: 0.85 for an 85% letter, 1.0 for a full guarantee.",
    )
    verified: bool | None = Field(
        default=None,
        description="Whether the letter has been confirmed with its issuer. "
        "Leave blank unless someone actually checked — None is 'not checked', "
        "which is different from False.",
    )


class RecognitionRatio(BaseModel):
    """The recognition ratio (담보인정비율) for one class of collateral — the
    bank's policy, not the asset's.

    Deliberately not a field on `Appraisal`. An appraisal is what an appraiser
    measured about the asset; a recognition ratio is what the bank decided to
    lend against it. Same collateral-type (종류) key, two different
    authorities, so they are
    entered apart and carry different `source` strings downstream.
    """

    kind: str = Field(
        description="Class of collateral (담보 종류). Must match the 종류 used "
        "under Appraised value — 부동산, 주식, 예금 — since the two are joined "
        "on it.",
    )
    ratio: float = Field(
        ge=0.0,
        le=1.0,
        description="Recognition ratio (담보인정비율) as a fraction: 0.70 is 70%. "
        "Not a percentage. Capped at 1.0 — recognising more than the asset was "
        "appraised at is not a haircut. This is the bank's own 여신 정책 figure; "
        "the banking expert has not confirmed the table (TBD-E11), so nothing "
        "entered here is authoritative yet.",
    )


class VatEntry(BaseModel):
    """One fiscal year's 부가세 과세표준, from a 부가가치세과세표준증명원."""

    fy: int = Field(description="The calendar year the 과세기간 falls in.")
    revenue: int = Field(
        ge=0,
        description="Declared taxable base (과세표준) for the whole year, in 원 — "
        "제1기 and 제2기 summed. "
        "Not 매출액: 과세표준 excludes 면세 supplies and includes taxable "
        "non-revenue supplies such as 고정자산 매각, so the two differ by a few "
        "percent by construction.",
    )


class ManualYear(BaseModel):
    """One fiscal year of figures typed in, because this case has no filing.

    Exactly the five lines the L2 variables divide — nothing else. A filing
    carries twenty, and transcribing the rest by hand would be twenty chances to
    mistype a number `dart_financials` reads for free from a real 감사보고서.

    Only `revenue` is expected on every year: V-23 and V-24 span fiscal years by
    definition, while V-21 and V-22 read the latest year alone. The other four
    may be null on older years without that meaning anything went wrong.
    """

    fy: int = Field(description="The calendar year the fiscal year ends in.")
    revenue: int | None = Field(default=None, description="매출액, in 원. V-23, V-24.")
    total_liabilities: int | None = Field(
        default=None, description="부채총계, in 원. V-21."
    )
    total_equity: int | None = Field(
        default=None, description="자본총계, in 원. V-21."
    )
    operating_income: int | None = Field(
        default=None, description="영업이익, in 원 — negative for a loss. V-22."
    )
    interest_expense: int | None = Field(
        default=None, description="이자비용, in 원. V-22."
    )


class NoFiling(BaseModel):
    """What DART and a 감사보고서 would have supplied, typed because neither exists.

    The normal path resolves a company against DART 기업개황 and reads its
    statements off the filing's own ACODE tags — free, deterministic, and
    impossible to mistype. This block exists for the case where there is no
    company to resolve and no filing to read: a fictional applicant, or a
    scenario fixture. It is the exception, and it says so in its name.

    Everything here is therefore a **typed** figure. `_from_form` stamps the
    resulting `LineItem`s with the form as their source, so nothing built from
    this block can ever name a filing as its origin — the same rule that keeps a
    hand-entered 과세표준 from claiming a page number.

    Absent (the default) means the ordinary path: resolve DART, read the filing.
    """

    reg_number: str | None = Field(
        default=None,
        description="사업자등록번호 (V-04), hyphenated — normally from DART 기업개황.",
        json_schema_extra={"path": "corp.reg_number"},
    )
    industry_code: str | None = Field(
        default=None,
        description="Industry code (업종코드, V-05) — normally DART's `induty_code`. "
        "A registration record, not a description of the business.",
        json_schema_extra={"path": "corp.industry_code"},
    )
    business_purpose: str | None = Field(
        default=None,
        description="What the company actually does (사업목적) — normally the "
        "일반사항 / 회사의 개요 sentence of its filing. The industry (업종) screen "
        "reads this and quotes from it, so enter a sentence, not a category.",
        json_schema_extra={"path": "corp.business_purpose"},
    )
    years_in_business: float | None = Field(
        default=None, ge=0,
        description="Business age (업력, V-06) in years — normally computed from "
        "DART's 설립일 against the evaluation date.",
        json_schema_extra={"path": "corp.years_in_business"},
    )
    existing_total: int | None = Field(
        default=None, ge=0,
        description="Existing borrowings (기존 여신, V-17) in 원 — normally the "
        "단기차입금, 장기차입금 and 유동성장기부채 lines summed off ACODE.",
        json_schema_extra={"path": "exposure.existing_total"},
    )
    statements: list[ManualYear] = Field(
        default_factory=list,
        description="One row per fiscal year (V-07), newest first.",
        json_schema_extra={"path": "fin.statements"},
    )


class CaseInput(BaseModel):
    """One applicant's form — `Raw Files/CaseN/case_input.json`.

    Stored per case folder rather than keyed by the business registration
    number (사업자등록번호), because the BRN
    does not exist until DART resolves `corp_name`. A form cannot key its own
    output on a value that only appears after the lookup the form triggers.
    """

    corp_name: str = Field(
        description="Company name (회사명) as DART registers it. 주식회사 / (주) / ㈜ are "
        "optional — `dart.bare_name` strips them before matching. This one field "
        "is the key to everything DART supplies: 사업자등록번호, 업종코드, 설립일, "
        "대표자, 주소, and the 감사보고서 itself.",
        json_schema_extra={"code": "—", "path": "corp.* (via DART)"},
    )
    corp_code: str | None = Field(
        default=None,
        description="DART's 8-digit key. Leave blank unless the name matches "
        "several companies — `resolve_corp` refuses to pick between them, and "
        "this is how you pick.",
        json_schema_extra={"code": "—", "path": "corp.corp_code"},
    )
    as_of: str = Field(
        description="The date the case is assessed at (평가기준일). 업력 is measured "
        "from it and stored, so a saved case stays reproducible. " + DATE_FORMAT,
        json_schema_extra={"code": "—", "path": "as_of"},
    )

    application: Application
    cb: CreditBureau
    tax: TaxStatus
    rating: Rating

    # Absent on a real case: DART resolves `corp_name` and the filing's ACODE
    # tags supply the statements, both free. Present only when there is neither
    # — a fictional applicant or a scenario fixture. See `NoFiling`.
    no_filing: NoFiling | None = Field(
        default=None,
        description="Typed stand-in for DART and the filing, for a case that has "
        "neither. Leave empty whenever a 감사보고서 is in the case folder — a "
        "figure read off ACODE cannot be mistyped and this one can.",
        json_schema_extra={"code": "—", "path": "corp.* / fin.statements / exposure"},
    )

    guarantee_letter: GuaranteeInput | None = Field(
        default=None,
        description="The guarantee letter (보증서) backing this application, if "
        "there is one. Takes precedence over any guarantee the filing's 주석 "
        "reports: that one describes what the company already had, this one "
        "backs the loan being asked for.",
        json_schema_extra={"code": "V-16", "path": "guarantee"},
    )
    appraisals: list[Appraisal] = Field(
        default_factory=list,
        description="Appraised value by class of collateral. No filing prints an "
        "appraisal, so "
        "this comes from a 감정평가서.",
        json_schema_extra={"code": "V-15", "path": "collateral[].appraised_value"},
    )
    recognition_ratios: list[RecognitionRatio] = Field(
        default_factory=list,
        description="담보인정비율 by class of collateral — **a bank input**, from "
        "the bank's own 여신 정책. Not stated by the applicant and not read off "
        "the 감정평가서: it is what the bank will lend against an appraised "
        "asset, not what the asset is worth. A 종류 with an 감정평가액 but no "
        "ratio here abstains V-26 rather than counting as zero.",
        # No V-code: the manuscript's L0 closes at V-18, and the ratio table is
        # TBD-E11 — a policy input to V-26, not a variable of its own.
        json_schema_extra={"code": "—", "path": "collateral[].recognition_ratio"},
    )
    vat_revenue: list[VatEntry] = Field(
        default_factory=list,
        description="VAT-declared revenue (과세표준) by fiscal year, newest first, "
        "up to 3 years. "
        "A 감사보고서 cannot supply this — its only 부가세 line is 부가가치세대급금, "
        "a balance-sheet asset.",
        json_schema_extra={"code": "V-08", "path": "fin.vat_revenue"},
    )
    group_total: int | None = Field(
        default=None,
        description="Affiliate exposure (계열 여신), in 원 — **excluding this "
        "borrower's own**. V-27 adds it to `exposure.existing_total`, so a "
        "figure that already included the borrower would count that exposure "
        "twice. A single filing establishes only the filer's own borrowings, so "
        "this comes from the bank's exposure system. Leave blank when there is "
        "no 계열; blank means none, not unknown.",
        json_schema_extra={"code": "V-18", "path": "exposure.group_total"},
    )
    caps: LendingCaps = Field(
        default_factory=LendingCaps,
        description="여신한도 — **a bank input**, from 은행법 제35조 and the "
        "bank's internal limit system. Not the applicant's, and in no filing. "
        "V-27 measures the request against these.",
        # No V-code: the manuscript's L0 closes at V-18, and the cap formula is
        # TBD-E12 — a policy input to V-27, not a variable of its own.
        json_schema_extra={"code": "—", "path": "exposure.caps"},
    )
