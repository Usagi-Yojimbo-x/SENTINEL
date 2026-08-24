from pathlib import Path
from eval.score import normalize, statements
import json

from .schema import (
    CreditCase,
    Derived,
    DerivedFin,
    DerivedSeries,
    DerivedValue,
    StatementSet,
)

# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

# name -> (operand keys, formula, denominator key). The formula's parameters are
# the operands in the same order, so a mismatch is a TypeError on the spot
# instead of silently wrong arithmetic. Every ratio is a percentage.
#
# The denominator is named separately because a non-positive one makes the ratio
# unevaluable rather than extreme — see `ratios`.
RATIOS = {
    "current_ratio": (
        ("current_assets", "current_liabilities"),
        lambda ca, cl: ca / cl * 100,
        "current_liabilities",
    ),
    "quick_ratio": (
        ("current_assets", "inventory", "current_liabilities"),
        lambda ca, inv, cl: (ca - inv) / cl * 100,
        "current_liabilities",
    ),
    "debt_to_equity": (
        ("total_liabilities", "total_equity"),
        lambda tl, te: tl / te * 100,
        "total_equity",
    ),
    "equity_ratio": (
        ("total_equity", "total_assets"),
        lambda te, ta: te / ta * 100,
        "total_assets",
    ),
}


def ratios(bal_sheet) -> dict[str, float | None]:
    norm_val, probs = normalize(bal_sheet)

    _ratios = {}
    for name, (parts, formula, denominator) in RATIOS.items():
        # An abstained line makes the ratio unevaluable, not zero — same
        # reasoning as the `skip` state in score.check.
        if any(key not in norm_val for key in parts):
            _ratios[name] = None
            continue

        # A non-positive denominator is unevaluable, not extreme. Zero would
        # raise; negative is worse — a 자본잠식 company divided by negative
        # equity reports a large *negative* 부채비율, which sorts as less
        # leveraged than a healthy one under any threshold. Abstaining is the
        # honest answer, and 자본잠식 is itself the signal.
        if norm_val[denominator] <= 0:
            _ratios[name] = None
            continue

        ratio = formula(*[norm_val[key] for key in parts])
        _ratios[name] = round(ratio, 2)

    return _ratios


# Later, to read all data from all the files and pass all identities
# to calculate ratios, read from cross-files
def calc_ratios(files_path: Path) -> dict[str, dict[int | None, dict]]:
    """Ratios per document, per fiscal year."""
    all_ratios = {}
    for run_file in sorted(files_path.glob("*.json")):
        data = json.loads(run_file.read_text(encoding="utf-8"))
        doc_key = run_file.stem

        all_ratios[doc_key] = {
            fy: ratios(bal_sheet) for fy, bal_sheet in statements(data)
        }

    return all_ratios


# --- L2 derived variables -----------------------------------------------------
# The functions above read saved run JSON; these read a CreditCase. Both are
# arithmetic over normalized line items, which is why they share a module.
#
# Every one of them goes through `score.normalize` rather than touching
# `LineItem.value` directly. Line items carry their own 단위, so a 천원 in one
# year against a 원 in the next produces a silently garbage answer — and V-23
# spans years by definition.


def latest(case: CreditCase) -> StatementSet | None:
    """The most recent fiscal year on the case.

    By `max(fy)`, not by position: `merge_statements` happens to sort
    newest-first, but depending on that couples this to a detail of the merge.
    """
    if not case.fin.statements:
        return None
    return max(case.fin.statements, key=lambda s: s.fy)


def _won(items: dict) -> tuple[dict[str, int], list]:
    """Scale a dict of {name: LineItem | None} to 원, dropping absent lines."""
    present = {k: v.model_dump() for k, v in items.items() if v is not None}
    return normalize(present)


def debt_ratio(case: CreditCase) -> DerivedValue:
    """V-21 부채비율 — total_liabilities / total_equity × 100, latest FY."""
    statement = latest(case)
    if statement is None:
        return DerivedValue(value=None, fy=[], reason="no statements")

    # Delegates to RATIOS so the formula and its non-positive-denominator guard
    # live in exactly one place. A null here is 자본잠식 or a missing operand.
    value = ratios(statement.balance_sheet.model_dump())["debt_to_equity"]
    if value is None:
        equity = statement.balance_sheet.total_equity
        reason = (
            "negative or zero equity (자본잠식)"
            if equity is not None and equity.value <= 0
            else "missing 부채총계 or 자본총계"
        )
        return DerivedValue(value=None, fy=[statement.fy], reason=reason)

    return DerivedValue(value=value, fy=[statement.fy])


def interest_coverage(case: CreditCase) -> DerivedValue:
    """V-22 이자보상배율 — operating_income / interest_expense, latest FY."""
    statement = latest(case)
    if statement is None:
        return DerivedValue(value=None, fy=[], reason="no statements")

    income = statement.income_statement
    values, _ = _won(
        {
            "operating_income": income.operating_income,
            "interest_expense": income.interest_expense,
        }
    )

    missing = [k for k in ("operating_income", "interest_expense") if k not in values]
    if missing:
        return DerivedValue(
            value=None, fy=[statement.fy], reason=f"missing {', '.join(missing)}"
        )

    # No interest expense means coverage is undefined, not infinite — a company
    # with no debt service has nothing to cover. Negative operating_income is
    # kept signed, unlike negative equity: failing to cover interest is a real
    # result and it orders correctly.
    if values["interest_expense"] <= 0:
        return DerivedValue(value=None, fy=[statement.fy], reason="no interest expense")

    ratio = values["operating_income"] / values["interest_expense"]
    return DerivedValue(value=round(ratio, 2), fy=[statement.fy])


def revenue_trend(case: CreditCase) -> DerivedValue:
    """V-23 매출 CAGR, as a percentage, over every fiscal year available."""
    by_fy = {}
    for statement in case.fin.statements:
        values, _ = _won({"revenue": statement.income_statement.revenue})
        if "revenue" in values:
            by_fy[statement.fy] = values["revenue"]

    years = sorted(by_fy)
    # Two years is one compounding interval. A single year has none, so there is
    # no rate to compute.
    if len(years) < 2:
        return DerivedValue(
            value=None, fy=years, reason=f"need 2+ fiscal years, have {len(years)}"
        )

    start, end = by_fy[years[0]], by_fy[years[-1]]
    if start <= 0:
        return DerivedValue(
            value=None, fy=years, reason=f"non-positive revenue in FY{years[0]}"
        )

    # Intervals, not years: FY2023–FY2025 is three years but two periods of
    # compounding. Using the year count instead would understate the rate.
    periods = len(years) - 1
    cagr = ((end / start) ** (1 / periods) - 1) * 100
    return DerivedValue(value=round(cagr, 2), fy=years)


def vat_gap(case: CreditCase) -> DerivedSeries:
    """V-24 신고매출 괴리율 — |매출액 − 과세표준| / 과세표준 × 100, per FY.

    감사보고서 매출액 and 부가세 과세표준 measure different things: 과세표준
    excludes 면세 supplies and picks up taxable non-revenue supplies such as
    고정자산 매각. A small gap is therefore normal and only its size carries
    information.

    The gap is unsigned, so it cannot say which of the two figures is larger —
    revenue declared short of what was audited and an ordinary 면세 mix produce
    the same number. Reading a direction out of it needs a signed variable.
    """
    audited: dict[int, int] = {}
    for statement in case.fin.statements:
        values, _ = _won({"revenue": statement.income_statement.revenue})
        if "revenue" in values:
            audited[statement.fy] = values["revenue"]

    # 과세표준 is filed per 과세기간 — 제1기 and 제2기 — so a fiscal year's
    # declared revenue is the sum of its periods, not a single line.
    #
    # A period whose 단위 doesn't scale abstains its whole year rather than
    # being dropped from the sum: dropping it would understate the denominator
    # and inflate the gap, turning a unit problem into a fabricated finding.
    # Same rule as `case.total_exposure`.
    declared: dict[int, int] = {}
    unscalable: set[int] = set()
    for period in case.fin.vat_revenue:
        values, problems = _won({"revenue": period.revenue})
        if problems or "revenue" not in values:
            unscalable.add(period.fy)
            continue
        declared[period.fy] = declared.get(period.fy, 0) + values["revenue"]

    years = sorted(set(audited) | set(declared) | unscalable, reverse=True)
    if not years:
        return DerivedSeries(
            value=None, fy=[], reason="no statements and no 과세표준증명원"
        )

    gaps: dict[int, float] = {}
    skipped: dict[int, str] = {}
    for fy in years:
        if fy in unscalable:
            skipped[fy] = "unrecognised 단위 on a 과세기간"
        elif fy not in audited:
            skipped[fy] = "no 매출액 for this fiscal year"
        elif fy not in declared:
            skipped[fy] = "no 과세표준 for this fiscal year"
        # A non-positive 과세표준 makes the gap unevaluable, not enormous —
        # the same denominator rule every other ratio here holds to.
        elif declared[fy] <= 0:
            skipped[fy] = "non-positive 과세표준"
        else:
            gaps[fy] = round(abs(audited[fy] - declared[fy]) / declared[fy] * 100, 2)

    if not gaps:
        return DerivedSeries(
            value=None,
            fy=[],
            reason="no evaluable fiscal year — see skipped",
            skipped=skipped,
        )

    return DerivedSeries(value=gaps, fy=sorted(gaps, reverse=True), skipped=skipped)


def derive(case: CreditCase) -> Derived:
    """Every L2 variable for one case."""
    return Derived(
        fin=DerivedFin(
            debt_ratio=debt_ratio(case),
            interest_coverage=interest_coverage(case),
            revenue_trend=revenue_trend(case),
            vat_gap=vat_gap(case),
        )
    )


if __name__ == "__main__":
    for doc_key, by_fy in calc_ratios(REPO_ROOT / "eval" / "runs").items():
        print(f"--- {doc_key}")
        for fy, values in sorted(by_fy.items(), key=lambda kv: kv[0] or 0):
            print(f"  FY{fy}: {values}")
