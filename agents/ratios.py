from pathlib import Path
from eval.score import normalize, statements
import json

from .schema import (
    BANK_POLICY_SOURCE,
    CreditCase,
    Derived,
    DerivedBound,
    DerivedCollateral,
    DerivedFin,
    DerivedLimit,
    DerivedSeries,
    DerivedTotal,
    DerivedValue,
    HeadroomComponent,
    RecognizedComponent,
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
        # raise; negative is worse — a company in capital erosion (자본잠식)
        # divided by negative equity reports a large *negative* debt ratio
        # (부채비율), which sorts as less leveraged than a healthy one under any
        # threshold. Abstaining is the honest answer, and the capital erosion is
        # itself the signal.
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
# `LineItem.value` directly. Line items carry their own unit (단위), so a 천원
# in one year against a 원 in the next produces a silently garbage answer — V-23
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
    """V-21 debt ratio (부채비율) — total_liabilities / total_equity × 100."""
    statement = latest(case)
    if statement is None:
        return DerivedValue(value=None, fy=[], reason="no statements", cause="input")

    # Delegates to RATIOS so the formula and its non-positive-denominator guard
    # live in exactly one place. A null here is capital erosion (자본잠식) or a
    # missing operand.
    value = ratios(statement.balance_sheet.model_dump())["debt_to_equity"]
    if value is None:
        equity = statement.balance_sheet.total_equity
        capital_erosion = equity is not None and equity.value <= 0
        reason = (
            "negative or zero equity (자본잠식)"
            if capital_erosion
            else "missing total liabilities (부채총계) or total equity (자본총계)"
        )
        # Capital erosion (자본잠식) is a fact about the company, not a gap in
        # the data — the
        # ratio is genuinely undefined and abstaining is the right answer.
        return DerivedValue(
            value=None,
            fy=[statement.fy],
            reason=reason,
            cause="domain" if capital_erosion else "input",
        )

    return DerivedValue(value=value, fy=[statement.fy])


def interest_coverage(case: CreditCase) -> DerivedValue:
    """V-22 interest coverage (이자보상배율) — operating_income / interest_expense."""
    statement = latest(case)
    if statement is None:
        return DerivedValue(value=None, fy=[], reason="no statements", cause="input")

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
            value=None,
            fy=[statement.fy],
            reason=f"missing {', '.join(missing)}",
            cause="input"
        )

    # No interest expense means coverage is undefined, not infinite — a company
    # with no debt service has nothing to cover. Negative operating_income is
    # kept signed, unlike negative equity: failing to cover interest is a real
    # result and it orders correctly.
    if values["interest_expense"] <= 0:
        return DerivedValue(
            value=None,
            fy=[statement.fy],
            reason="no interest expense",
            cause="domain",
        )

    ratio = values["operating_income"] / values["interest_expense"]
    return DerivedValue(value=round(ratio, 2), fy=[statement.fy])


def revenue_trend(case: CreditCase) -> DerivedValue:
    """V-23 revenue (매출) CAGR, as a percentage, over every fiscal year."""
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
            value=None,
            fy=years,
            reason=f"need 2+ fiscal years, have {len(years)}",
            cause="input"
        )

    start, end = by_fy[years[0]], by_fy[years[-1]]
    if start <= 0:
        return DerivedValue(
            value=None,
            fy=years,
            reason=f"non-positive revenue in FY{years[0]}",
            cause="domain"
        )

    # Intervals, not years: FY2023–FY2025 is three years but two periods of
    # compounding. Using the year count instead would understate the rate.
    periods = len(years) - 1
    cagr = ((end / start) ** (1 / periods) - 1) * 100
    return DerivedValue(value=round(cagr, 2), fy=years)


def vat_gap(case: CreditCase) -> DerivedSeries:
    """V-24 declared-revenue gap (신고매출 괴리율) — |audited revenue − VAT tax
    base| / VAT tax base × 100, per FY.

    Audited revenue (감사보고서 매출액) and the VAT tax base (부가세 과세표준)
    measure different things: the tax base excludes tax-exempt (면세) supplies
    and picks up taxable non-revenue supplies such as fixed-asset disposals
    (고정자산 매각). A small gap is therefore normal and only its size carries
    information.

    The gap is unsigned, so it cannot say which of the two figures is larger —
    revenue declared short of what was audited and an ordinary tax-exempt mix
    produce the same number. Reading a direction needs a signed variable.
    """
    audited: dict[int, int] = {}
    for statement in case.fin.statements:
        values, _ = _won({"revenue": statement.income_statement.revenue})
        if "revenue" in values:
            audited[statement.fy] = values["revenue"]

    # The VAT tax base (과세표준) is filed per tax period (과세기간) — 제1기 and
    # 제2기 — so a fiscal year's declared revenue is the sum of its periods, not
    # a single line.
    #
    # A period whose unit (단위) doesn't scale abstains its whole year rather than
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
            value=None,
            fy=[],
            reason="no statements and no VAT tax-base certificate (과세표준증명원)",
            cause="input"
        )

    gaps: dict[int, float] = {}
    skipped: dict[int, str] = {}
    skipped_cause: dict[int, str] = {}
    for fy in years:
        if fy in unscalable:
            skipped[fy] = "unrecognised unit (단위) on a tax period (과세기간)"
            skipped_cause[fy] = "input"
        elif fy not in audited:
            skipped[fy] = "no revenue (매출액) for this fiscal year"
            skipped_cause[fy] = "input"
        elif fy not in declared:
            skipped[fy] = "no VAT tax base (과세표준) for this fiscal year"
            skipped_cause[fy] = "input"
        # A non-positive tax base makes the gap unevaluable, not enormous —
        # the same denominator rule every other ratio here holds to. The figure
        # arrived; it just cannot be a denominator.
        elif declared[fy] <= 0:
            skipped[fy] = "non-positive VAT tax base (과세표준)"
            skipped_cause[fy] = "domain"
        else:
            gaps[fy] = round(abs(audited[fy] - declared[fy]) / declared[fy] * 100, 2)

    if not gaps:
        return DerivedSeries(
            value=None,
            fy=[],
            reason="no evaluable fiscal year — see skipped",
            # The year-level causes decide the variable's: if every skip was a
            # domain fact, the variable abstained correctly.
            cause=(
                "domain"
                if skipped_cause and set(skipped_cause.values()) == {"domain"}
                else "input"
            ),
            skipped=skipped,
            skipped_cause=skipped_cause,
        )

    return DerivedSeries(
        value=gaps,
        fy=sorted(gaps, reverse=True),
        skipped=skipped,
        skipped_cause=skipped_cause,
    )


# --- L4 derived variables -----------------------------------------------------
# V-26 reads an L0 appraisal and a bank policy ratio rather than the statements,
# which is what puts it a layer above the four above it.


def recognized_value(case: CreditCase) -> DerivedTotal:
    """V-26 recognized collateral value (담보인정가액) — Σ (appraised value
    (감정평가액) × recognition ratio (담보인정비율) − prior claims (선순위채권)),
    summed over collateral type (종류), from V-15.

    **Summed by type, not by row.** The form supplies one appraisal report
    (감정평가서) figure per class and `process` broadcasts it onto every row of
    that class, correctly — each real-estate (부동산) row really is covered by
    the real-estate appraisal. Summing row-wise would then count one appraisal
    once per row, and the row count is not a count of assets anyway: an audit
    report (감사보고서) discloses the same pledge in both the borrowings (차입금)
    and contingent-liabilities (우발채무) notes, and the notes (주석) chain
    harvests both (PROJECT_SPEC §13). Grouping by type makes both unreachable.

    The ratio is the bank's, not the asset's, so the result records where it came
    from in `policy`. TBD-E11 is still open — nothing here is expert-confirmed.
    """
    if not case.collateral:
        return DerivedTotal(
            value=None,
            fy=[],
            reason="no collateral rows on the case",
            cause="input",
        )

    # Group by collateral type (종류). Rows of one class share an appraisal and
    # a ratio; what differs between them is the registered amount (설정금액),
    # which V-26 does not read.
    by_kind: dict[str, list] = {}
    for item in case.collateral:
        by_kind.setdefault(item.kind, []).append(item)

    components: list[RecognizedComponent] = []
    total = 0.0
    fy: set[int] = set()
    abstain: str | None = None

    for kind, rows in by_kind.items():
        # One appraised value per type. `_won` drops absent lines and reports
        # an unrecognised unit (단위), which must abstain rather than vanish.
        seen: set[int] = set()
        unscalable = False
        for row in rows:
            values, problems = _won({"appraised_value": row.appraised_value})
            if problems:
                unscalable = True
            elif "appraised_value" in values:
                seen.add(values["appraised_value"])
                if row.appraised_value.fy is not None:
                    fy.add(row.appraised_value.fy)

        ratio = next((r.recognition_ratio for r in rows if r.recognition_ratio is not None), None)
        # One lien figure per type, same as the appraisal it is deducted from:
        # the form states prior claims (선순위채권) per class, not per row.
        liens = max((r.senior_liens for r in rows), default=0)

        if unscalable:
            # Dropping the component would understate the total and turn a unit
            # problem into a fabricated finding. Same rule as `total_exposure`.
            reason = "unrecognised unit (단위) on an appraised value (감정평가액)"
            abstain = abstain or f"{reason} (종류 {kind})"
        elif len(seen) > 1:
            # Unreachable while appraisals are keyed by type; reachable the
            # moment they go per-row. The model must not silently pick one.
            reason = "conflicting appraised values (감정평가액) for this type (종류)"
            abstain = abstain or f"{reason} (종류 {kind})"
        elif not seen:
            # No appraisal is an absence, not an abstention: this type simply
            # contributes nothing, and the others still add up.
            reason = "no appraised value (감정평가액) for this type (종류)"
        elif ratio is None:
            # A missing ratio is different. Treating it as zero would understate
            # the recognized value (담보인정가액) with no visible cause, so it
            # abstains the whole total.
            reason = "no recognition ratio (담보인정비율) for this type (종류)"
            abstain = abstain or f"{reason} (종류 {kind})"
        else:
            reason = None

        appraised = seen.pop() if len(seen) == 1 else None
        # 유효담보가액 = 감정평가액 × 담보인정비율 − 선순위채권. The deduction comes
        # after the haircut, not before: the ratio is what the bank will lend
        # against the asset's value, while a prior lien is a claim on the
        # proceeds. Applying the ratio to a net figure would haircut the lien
        # too and understate the bank's own position.
        #
        # Floored at zero. A type pledged behind liens larger than its
        # recognized value contributes nothing; a negative would net against
        # another type's collateral, which no lien does.
        recognized = (
            round(max(appraised * ratio - liens, 0.0), 2)
            if reason is None and appraised is not None and ratio is not None
            else None
        )
        if recognized is not None:
            total += recognized

        components.append(
            RecognizedComponent(
                kind=kind,
                appraised_value=appraised,
                ratio=ratio,
                senior_liens=liens,
                recognized=recognized,
                reason=reason,
                cause="input" if reason else None,
            )
        )

    # Components are kept even when the total abstains: an analyst handed a bare
    # null cannot tell a missing appraisal from a missing policy.
    if abstain is not None:
        return DerivedTotal(
            value=None,
            fy=sorted(fy, reverse=True),
            reason=abstain,
            cause="input",
            policy=BANK_POLICY_SOURCE,
            components=components,
        )

    if not any(c.recognized is not None for c in components):
        return DerivedTotal(
            value=None,
            fy=sorted(fy, reverse=True),
            reason="no collateral type (종류) has both an appraised value "
            "(감정평가액) and a recognition ratio (담보인정비율)",
            cause="input",
            policy=BANK_POLICY_SOURCE,
            components=components,
        )

    return DerivedTotal(
        value=round(total, 2),
        fy=sorted(fy, reverse=True),
        policy=BANK_POLICY_SOURCE,
        components=components,
    )


def limit_headroom(case: CreditCase) -> DerivedBound:
    """V-27 lending-limit headroom (여신한도 여유) — caps − (existing exposure
    + affiliate exposure + requested amount), i.e. 기존 여신 + 계열 여신 +
    신청금액.

    Two caps, because R-31 reads a breach of either: the single-borrower limit
    (동일인 한도) covers this borrower alone, the borrower-group limit
    (동일차주(계열) 한도) covers the borrower plus its affiliates (계열). The
    headline figure is the **binding** one — the minimum — because a case can sit
    comfortably inside one and breach the other, and a single number that hid
    that would be worse than none. Both appear in `components` regardless.

    `group_total` is the affiliates' exposure *excluding* this borrower (see its
    field description), so adding it to `existing_total` does not double-count.

    A negative headroom is returned signed rather than abstained: a breach is the
    result R-31 exists to read, and it orders correctly. That is the
    `interest_coverage` rule, not the `debt_ratio` one — nothing here is a
    denominator.
    """
    caps = case.exposure.caps
    amount = case.application.amount

    # Operands through `normalize`, never `LineItem.value` — existing exposure
    # (기존 여신) is summed by `total_exposure` from lines that may each carry a
    # different unit (단위).
    values, problems = _won(
        {
            "existing_total": case.exposure.existing_total,
            "group_total": case.exposure.group_total,
        }
    )
    if problems:
        return DerivedBound(
            value=None,
            fy=[],
            reason="unrecognised unit (단위) on an exposure line",
            cause="input",
            policy=BANK_POLICY_SOURCE,
        )

    fy = [
        item.fy
        for item in (case.exposure.existing_total, case.exposure.group_total)
        if item is not None and item.fy is not None
    ]

    # A null `existing_total` means `total_exposure` could not compute one, not
    # that the borrower has no debt — so it abstains rather than counting zero.
    # A blank `group_total` is the opposite: the form says to leave it blank when
    # there is no affiliate group (계열), so blank is a fact and zero is right.
    existing = values.get("existing_total")
    group = values.get("group_total", 0)

    plans = [
        ("single_borrower", caps.single_borrower, existing, amount),
        ("group", caps.group, existing, group + amount),
    ]

    components: list[HeadroomComponent] = []
    for name, limit, own, rest in plans:
        if limit is None:
            reason, committed, headroom = (
                "no lending limit (여신한도) entered for this cap", None, None
            )
        elif own is None:
            reason, committed, headroom = (
                "no existing exposure (기존 여신) total — "
                "see exposure.existing_total",
                None,
                None,
            )
        else:
            reason, committed = None, own + rest
            headroom = round(float(limit - committed), 2)
        components.append(
            HeadroomComponent(
                cap=name, limit=limit, committed=committed,
                headroom=headroom, reason=reason,
                cause="input" if reason else None,
            )
        )

    evaluable = [c.headroom for c in components if c.headroom is not None]
    if not evaluable:
        # Components carry the cause, as V-26's do: a reader handed a bare null
        # cannot tell a missing cap from a missing exposure total.
        return DerivedBound(
            value=None,
            fy=sorted(set(fy), reverse=True),
            reason="no evaluable lending limit (여신한도) — see components",
            cause="input",
            policy=BANK_POLICY_SOURCE,
            components=components,
        )

    return DerivedBound(
        value=min(evaluable),
        fy=sorted(set(fy), reverse=True),
        policy=BANK_POLICY_SOURCE,
        components=components,
    )


def derive(case: CreditCase) -> Derived:
    """Every derived variable for one case — L2 (fin) and L4 (collateral, limit)."""
    return Derived(
        fin=DerivedFin(
            debt_ratio=debt_ratio(case),
            interest_coverage=interest_coverage(case),
            revenue_trend=revenue_trend(case),
            vat_gap=vat_gap(case),
        ),
        collateral=DerivedCollateral(recognized_value=recognized_value(case)),
        limit=DerivedLimit(headroom=limit_headroom(case)),
    )


if __name__ == "__main__":
    for doc_key, by_fy in calc_ratios(REPO_ROOT / "eval" / "runs").items():
        print(f"--- {doc_key}")
        for fy, values in sorted(by_fy.items(), key=lambda kv: kv[0] or 0):
            print(f"  FY{fy}: {values}")
