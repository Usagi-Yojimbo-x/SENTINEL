"""Pydantic models for a credit case: what the documents say, what the applicant
asked for, and what a credit bureau reports."""

from typing import Literal
from pydantic import BaseModel, Field

# Korean filings print dates as "2026 년 7 월 20 일". Without an explicit format
# the model echoes whatever the page shows, so the same document yields ISO one
# run and 2026년 7월 20일 the next. Every date field pins the format.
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
    """One 과세기간's declared revenue."""

    fy: int  # 제1기 and 제2기 of one year share an fy; callers sum on it
    revenue: LineItem  # 과세표준


# --- Case inputs no document provides ----------------------------------------
# The loan request comes from the applicant; the bureau figures come from KED /
# NICE, which are commercial APIs behind corporate contracts. Both are mocked so
# the pipeline runs end to end, but the shapes are what the real sources return.

PURPOSE = Literal["운전자금", "시설자금", "창업자금", "대환"]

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


class Application(BaseModel):
    """The loan request. Applicant-supplied, not extracted from any document."""

    amount: int = Field(
        ge=0,
        description="Requested principal, in 원. Whole 원 — not 천원, not 백만원.",
        json_schema_extra={"code": "V-01", "path": "application.amount"},
    )
    purpose: PURPOSE = Field(
        description="Purpose of the facility (자금용도). One of 운전자금, 시설자금, 창업자금, 대환.",
        json_schema_extra={"code": "V-02", "path": "application.purpose"},
    )
    tenor_months: int = Field(
        ge=1,
        description="Facility tenor, in months. 36 means three years.",
        json_schema_extra={"code": "V-03", "path": "application.tenor_months"},
    )


class Delinquency(BaseModel):
    """One subject's delinquency record.

    Both fields are here because published criteria read both. Default is 90일
    이상 연체 (이크레더블 p1) / 3개월 연체 under 바젤2 포괄정의 (NICE디앤비 p8),
    and 이크레더블 p11 grades 연체 by amount crossed with duration —
    소액단기 (15백만원 미만 & 3개월 미만), 소액장기, 고액 (15백만원 이상).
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
    ceo_grade: int = Field(
        ge=1,
        le=1000,
        description="The CEO's NICE personal credit score (개인신용평점), 1–1000. "
        "Higher is better — this is "
        "the score, not the retired 1–10 등급 scale.",
        json_schema_extra={"code": "V-11", "path": "cb.ceo_grade"},
    )
    ceo_delinquency: Delinquency = Field(
        description="The CEO's personal delinquency record. A 대표이사's own credit is read "
        "alongside the company's.",
        json_schema_extra={"code": "V-12", "path": "cb.ceo_delinquency"},
    )


class TaxStatus(BaseModel):
    """국세·지방세 납세 상태 — mocked.

    The real source is a 납세증명서 (국세) and a 지방세납세증명서, which the
    applicant requests from 홈택스 / 위택스. Neither filing carries any arrears
    information: 법인세비용 in the 주석 is an expense line, not a payment status.
    """

    arrears_flag: bool = Field(
        description="Whether the company is in arrears (체납), from the 납세증명서. "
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


# --- The credit case ---------------------------------------------------------
# The credit-eval stage's input contract. Extraction models above hold only what
# a page physically prints; everything derived, fetched, or mocked is assembled
# around them here, so the model is never asked for a number no document has.


class CorpProfile(BaseModel):
    """기업개황 — DART's own record of a company. Free, and not an LLM call."""

    corp_code: str  # DART's 8-digit key
    corp_name: str
    reg_number: str  # 사업자등록번호, hyphenated
    # DART's 업종코드, verbatim. Its docs name no taxonomy and state no length,
    # and the width really does vary: 삼성전자 is "264", 이앤케이 "46315". The
    # codes nest like KSIC (26 → 264, 46 → 463 → 46315), so a rule keyed on 업종
    # must compare a prefix — matching a whole string against a 5-digit table
    # would silently miss every 3-digit company.
    industry_code: str
    established_date: str = Field(description=DATE_FORMAT)  # 설립일
    ceo: str
    address: str


class CaseCorp(CorpProfile):
    """A corp profile pinned to one evaluation date.

    `years_in_business` is stored rather than computed on read so a saved case
    stays reproducible — recomputing it against today would silently drift.
    `CreditCase.as_of` is the date it was measured from.
    """

    years_in_business: float


class Collateral(CollateralItem):
    """A collateral row on the case: what the filing printed, plus an appraisal."""

    appraised_value: LineItem | None  # 감정평가액 — MOCKED, no document source


class CaseFinancials(BaseModel):
    """fin.* — statements merged across filings, plus 부가세 신고매출."""

    statements: list[StatementSet]  # newest fy first, up to 3
    vat_revenue: list[VatPeriod]  # empty until a 과세표준증명원 exists

    def by_fy(self) -> dict[int, StatementSet]:
        return {s.fy: s for s in self.statements}


class CaseExposure(Exposure):
    """Exposure with the group figure a single filing can't establish alone."""

    group_total: LineItem | None  # 계열 합산 여신 — MOCKED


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
    guarantee: GuaranteeLetter | None
    exposure: CaseExposure


# --- L2: derived, not collected -----------------------------------------------
# Everything above is collected — read off a document, fetched from DART, or
# mocked. Everything below is computed from it. The split is kept in the type
# system so nothing blurs what a filing said against what arithmetic concluded.


class DerivedValue(BaseModel):
    """One derived variable, with the evidence for reading it.

    `fy` is not decoration. A revenue CAGR over two fiscal years is a one-year
    growth rate, and the only way a reader can tell it apart from a genuine
    three-year figure is by seeing which years went into it.
    """

    value: float | None
    fy: list[int]  # the fiscal years actually used, in the order used
    reason: str | None = None  # set only when value is None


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
    # fy -> why that year has no value. A missing year is an abstention with a
    # cause, not an absence — same reasoning as the `skip` state in score.check.
    skipped: dict[int, str] = Field(default_factory=dict)


class DerivedFin(BaseModel):
    """Financial variables derived from `CreditCase.fin`."""

    debt_ratio: DerivedValue  # V-21, 부채비율
    interest_coverage: DerivedValue  # V-22, 이자보상배율
    revenue_trend: DerivedValue  # V-23, 매출 CAGR
    vat_gap: DerivedSeries  # V-24, 부가세 신고매출 괴리율


class Derived(BaseModel):
    """L2 variables computed from a CreditCase. Nothing here was collected."""

    fin: DerivedFin


# --- L3: rated, not computed --------------------------------------------------
# The bank's own obligor model owns this. Nothing here is derived from the
# variables above — the grade and the PD arrive from the CRS and are consumed as
# given (E10). Computing either from the ratios would be reimplementing a model
# that already exists, which INV-5 forbids.

# 내부 차주등급. A bank's own scale, distinct from any bureau's — 1 is best.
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

    `confidence` and `rationale` are deliberately absent. E10 states the
    interface returns 차주등급, 부도확률, and contributing factors; adding fields
    a real CRS may not return would be inventing interface surface, which is the
    opposite of consuming an output as given.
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
    contributing_factors: list[str] = Field(
        description="What the model reports as driving the grade, one per line. "
        "Copied from the CRS response, not written here.",
    )
    as_of: str = Field(description="Date the rating was retrieved. " + DATE_FORMAT)


# --- L0: the form ------------------------------------------------------------
# The input surface for everything no document answers. A 감사보고서 supplies the
# statements and the 주석; DART supplies the company. Everything below comes from
# a system this project cannot reach — KED/NICE, 홈택스/위택스, a 감정평가서, the
# bank's own CRS — so a person enters it, and `source` says so downstream.
#
# Every field carries `description` (what the format is) and `json_schema_extra`
# (`code`, `path`), so `ui/form.py` renders its own help and cannot drift from
# this contract.

# What a mocked LineItem names as its origin, so a typed number is never mistaken
# for one read off a filing.
FORM_SOURCE = "form:case_input.json"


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


class CaseInput(BaseModel):
    """One applicant's form — `Raw Files/CaseN/case_input.json`.

    Stored per case folder rather than keyed by 사업자등록번호, because the BRN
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

    appraisals: list[Appraisal] = Field(
        default_factory=list,
        description="Appraised value by class of collateral. No filing prints an "
        "appraisal, so "
        "this comes from a 감정평가서.",
        json_schema_extra={"code": "V-15", "path": "collateral[].appraised_value"},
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
        description="Group-wide exposure (계열 합산 여신), in 원. A single filing "
        "establishes only the "
        "filer's own borrowings, so an affiliate total has to come from the "
        "bank's exposure system. Leave blank when there is no 계열.",
        json_schema_extra={"code": "V-18", "path": "exposure.group_total"},
    )
