"""Builders for hand-made `CreditCase`s.

The derived variables are pure functions of a `CreditCase`, but constructing one
means filling every L1 field whether or not the variable under test reads it.
That boilerplate lives here so a test file shows only what it is actually
varying — the collateral rows, or the exposure and its caps.
"""

from agents.schema import (
    CaseGuarantee,
    Application,
    BalanceSheet,
    IncomeStatement,
    StatementSet,
    CaseCorp,
    CaseExposure,
    CaseFinancials,
    Collateral,
    CreditBureau,
    CreditCase,
    Delinquency,
    LendingCaps,
    LineItem,
    TaxStatus,
)

CLEAN = Delinquency(is_delinquent=False, max_overdue_days=0, overdue_amount=0)


def money(value: int, unit: str = "원", fy: int | None = 2025, source: str = "form:case_input.json") -> LineItem:
    """A LineItem, stamped the way `_from_form` stamps a form-supplied figure."""
    return LineItem(value=value, unit=unit, source=source, page="-", fy=fy)


def collateral(
    kind: str,
    appraised: LineItem | None,
    ratio: float | None,
    senior_liens: int = 0,
) -> Collateral:
    """One collateral row. 설정금액 is absent — V-26 never reads it."""
    return Collateral(
        kind=kind, provider=None, registered_amount=None, note=None,
        appraised_value=appraised, recognition_ratio=ratio,
        senior_liens=senior_liens,
    )


def balance_sheet(fy: int = 2025, **overrides: LineItem | None) -> BalanceSheet:
    """A balance sheet that satisfies all three identities, unless overridden.

    자산 100 = 부채 60 + 자본 40, split 70/30 and 40/20, so `score.check` returns
    three passes. Override any field to make an identity fail or skip.
    """
    base = {
        "total_assets": money(100, fy=fy), "current_assets": money(70, fy=fy),
        "noncurrent_assets": money(30, fy=fy), "total_liabilities": money(60, fy=fy),
        "current_liabilities": money(40, fy=fy), "noncurrent_liabilities": money(20, fy=fy),
        "total_equity": money(40, fy=fy), "cash": money(10, fy=fy),
        "trade_receivables": money(5, fy=fy), "inventory": money(5, fy=fy),
        "short_term_borrowings": money(5, fy=fy), "trade_payables": money(5, fy=fy),
    }
    return BalanceSheet(**{**base, **overrides})


def income_statement(fy: int = 2025, **overrides: LineItem | None) -> IncomeStatement:
    base = {
        "revenue": money(100, fy=fy), "cost_of_sales": money(60, fy=fy),
        "gross_profit": money(40, fy=fy), "sga": money(20, fy=fy),
        "operating_income": money(20, fy=fy), "interest_expense": money(5, fy=fy),
        "pretax_income": money(15, fy=fy), "net_income": money(10, fy=fy),
    }
    return IncomeStatement(**{**base, **overrides})


def statement(fy: int = 2025, **overrides) -> StatementSet:
    return StatementSet(
        fy=fy,
        balance_sheet=overrides.get("balance_sheet") or balance_sheet(fy),
        income_statement=overrides.get("income_statement") or income_statement(fy),
    )


def case(
    *rows: Collateral,
    amount: int = 1,
    purpose: str = "Facility",
    tenor_months: int = 12,
    existing_total: LineItem | None = None,
    group_total: LineItem | None = None,
    caps: LendingCaps | None = None,
    statements: list[StatementSet] | None = None,
    industry_code: str = "68211",
    business_purpose: str | None = None,
    corp_grade: str = "BBB",
    ceo_delinquent: bool = False,
    arrears: bool = False,
    years_in_business: float = 26.0,
    loan_type: str | None = None,
    request_type: str | None = None,
    guarantee: CaseGuarantee | None = None,
) -> CreditCase:
    """A CreditCase carrying only what the derived variables under test read."""
    return CreditCase(
        as_of="2026-08-01",
        application=Application(
            amount=amount, purpose=purpose, tenor_months=tenor_months,
            loan_type=loan_type, request_type=request_type,
        ),
        corp=CaseCorp(
            corp_code="00000000", corp_name="테스트", reg_number="000-00-00000",
            industry_code=industry_code, established_date="2000-01-01",
            ceo="테스트", address="서울", years_in_business=years_in_business,
            business_purpose=business_purpose,
        ),
        fin=CaseFinancials(statements=statements or [], vat_revenue=[]),
        cb=CreditBureau(
            corp_grade=corp_grade, corp_delinquency=CLEAN, ceo_grade=6,
            ceo_delinquency=Delinquency(
                is_delinquent=ceo_delinquent,
                max_overdue_days=90 if ceo_delinquent else 0,
                overdue_amount=1_000_000 if ceo_delinquent else 0,
            ),
        ),
        tax=TaxStatus(arrears_flag=arrears, arrears_amount=0, as_of="2026-08-01"),
        collateral=list(rows),
        guarantee=guarantee,
        exposure=CaseExposure(
            short_term_borrowings=None, long_term_borrowings=None,
            current_portion_ltd=None, existing_total=existing_total,
            group_total=group_total, caps=caps or LendingCaps(),
        ),
    )
