"""Stage 7 — the R-70 monitoring triggers over a granted loan's account events.

Every threshold comes from `policy_config.yaml`. An alert is `warn` and sends the
case back to an analyst; `skip` is a trigger that could not be evaluated.
"""

from datetime import date

from ..confidence import Evidence
from ..schema import AccountEvent, CreditCase
from ..utils import load_config
from .policy import POLICY_CONFIG_PATH
from .ratios import _won


def _day(text: str) -> date:
    return date.fromisoformat(text)


def check_events(
    case: CreditCase,
    events: list[AccountEvent],
    as_of: str,
    config: dict | None = None,
) -> list[Evidence]:
    """Every R-70 trigger over the events after the application, up to `as_of`.

    Args:
        case: the decided case; its `as_of` opens the window.
        events: the account events file, in any order.
        as_of: the simulated clock. Nothing dated after it is visible.
        config: optional override, for tests that pin a threshold.
    """
    cfg = (config or load_config(POLICY_CONFIG_PATH))["monitoring"]
    start, end = _day(case.as_of), _day(as_of)
    seen = [e for e in events if start < _day(e.on) <= end]

    return [
        *_overdue(seen, end, cfg["payment_overdue_days"]["value"]),
        *_revenue_drop(case, seen, cfg["revenue_drop_pct"]["value"]),
        *_new_arrears(seen),
        # R-74 needs covenant terms, and no contract holds any: the build pack
        # calls them V-28, which the spec uses for `spread_bp`.
        Evidence(name="R-74", status="skip",
                 detail="no covenant terms in the case — V-28 conflict, ask the bank"),
    ]


def _overdue(seen: list[AccountEvent], end: date, min_days: int) -> list[Evidence]:
    """R-71. A payment still unpaid at `end` is overdue up to `end`."""
    alerts = []
    for e in seen:
        if e.kind != "payment":
            continue
        paid = e.paid_on is not None and _day(e.paid_on) <= end
        late = ((_day(e.paid_on) if paid else end) - _day(e.on)).days
        if late >= min_days:
            alerts.append(Evidence(
                name="R-71", status="warn",
                detail=f"payment due {e.on} " + (f"paid {e.paid_on}" if paid else "unpaid")
                + f", {late} day(s) overdue (연체)",
            ))
    return alerts


def _revenue_drop(
    case: CreditCase, seen: list[AccountEvent], min_drop: float | None
) -> list[Evidence]:
    """R-72. Each reported year against the year before, from the statements or
    an earlier report."""
    reports = [e for e in seen if e.kind == "revenue"]
    if not reports:
        return []
    if min_drop is None:
        return [Evidence(name="R-72", status="skip",
                         detail="revenue (매출) drop threshold unset (TBD-E23)")]

    by_fy: dict[int, int] = {}
    for statement in case.fin.statements:
        values, _ = _won({"revenue": statement.income_statement.revenue})
        if "revenue" in values:
            by_fy[statement.fy] = values["revenue"]
    for e in reports:
        if e.fy is not None and e.amount is not None:
            by_fy[e.fy] = e.amount

    alerts = []
    for e in reports:
        prior = by_fy.get(e.fy - 1) if e.fy is not None else None
        if e.amount is None or not prior or prior <= 0:
            alerts.append(Evidence(
                name="R-72", status="skip",
                detail=f"revenue (매출) reported {e.on}: no positive prior year to compare",
            ))
            continue
        drop = round((prior - e.amount) / prior * 100, 1)
        if drop >= min_drop:
            alerts.append(Evidence(
                name="R-72", status="warn",
                detail=f"revenue (매출) FY{e.fy} {e.amount:,}원, down {drop}% "
                f"on FY{e.fy - 1} ({prior:,}원)",
            ))
    return alerts


def _new_arrears(seen: list[AccountEvent]) -> list[Evidence]:
    """R-73. Any tax arrears or bureau delinquency after the application is new."""
    words = {
        "tax_arrears": "new tax arrears (체납)",
        "cb_delinquency": "new credit-bureau delinquency (연체)",
    }
    return [
        Evidence(
            name="R-73", status="warn",
            detail=f"{words[e.kind]} on {e.on}"
            + (f", {e.amount:,}원" if e.amount is not None else ""),
        )
        for e in seen if e.kind in words
    ]
