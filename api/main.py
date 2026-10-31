"""The analyst's review screen — stage 6, as a web application.

Replaces the Streamlit console for the one surface an analyst actually uses. Two
reasons it is not Streamlit:

- **Events.** Streamlit re-runs the whole script on every interaction and has no
  notion of "this panel was expanded", so the verification measure the study
  needs could not be recorded. Here it is a POST (`api/events.py`).
- **Resumption.** The graph suspends on `interrupt()` and resumes by thread id,
  which is request/response shaped. Streamlit's session state was carrying what
  the checkpointer already holds.

The graph is reached through `agents.chat`'s configuration helpers so that a case
opened here and a case opened in the chat console are the *same* thread, not two
divergent histories of one loan.

    uv run uvicorn api.main:app --reload
"""

import hmac
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from langgraph.types import Command

from agents.tools.ratios import _won
from agents.chat import CASES, _config, _pending
from agents.graph import GRAPH, OUTCOMES, CaseState, Decision, history
from api import events
from api.money import parse_ratio, parse_won

# 1억 = 100,000,000원. Korean credit figures are read in 억 and written in 원,
# so both are shown: the 원 figure is the one that is true, the 억 figure is the
# one an analyst can hold in their head.
EOK = 100_000_000

HERE = Path(__file__).resolve()
REPO_ROOT = HERE.parent.parent
load_dotenv(REPO_ROOT / ".env")

app = FastAPI(title="Sentinel — credit review")


@app.middleware("http")
async def never_cache(request: Request, call_next):
    """Every page here reports mutable state, so none of it may be cached.

    Without this, going Back after running a case shows the queue as it was
    before the run — the row still offering "Run" on a case that is now waiting
    at the gate. The page is not stale data, it is a lie about where the case
    is.
    """
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store, must-revalidate"
    return response
templates = Jinja2Templates(directory=str(HERE.parent / "templates"))
security = HTTPBasic()


def analyst(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    """Who is signed in. Fails closed: no credentials configured, no access.

    `compare_digest` on both halves, so neither the username nor the password
    can be recovered a character at a time from response timing. The name is not
    decoration — it is the subject of every row in the event log.
    """
    user = os.environ.get("SENTINEL_USER", "")
    password = os.environ.get("SENTINEL_PASSWORD", "")
    if not user or not password:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "SENTINEL_USER and SENTINEL_PASSWORD are not set on the server",
        )

    ok = hmac.compare_digest(credentials.username, user) and hmac.compare_digest(
        credentials.password, password
    )
    if not ok:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "not signed in",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def scaled(item) -> int | None:
    """A LineItem in 원, through `normalize` — never `LineItem.value`.

    Reading `.value` directly would print a 천원 line as though it were 원. The
    form only writes 원 today, but that is a property of the current input path
    and not of the contract.
    """
    if item is None:
        return None
    if isinstance(item, (int, float)):
        return int(item)
    values, _ = _won({"x": item})
    return values.get("x")


def won(amount) -> str:
    """A 원 figure as an analyst reads it, with the 억 scale alongside.

    Takes an int or a LineItem: the caller should not have to know which of the
    two a given field happens to be.
    """
    value = scaled(amount)
    if value is None:
        return "—"
    return f"{value:,.0f}원 ({value / EOK:,.1f}억)"


def _state(case_id: str) -> CaseState | None:
    """The finished case from the checkpoint, or None if it has never run."""
    values = GRAPH.get_state(_config(case_id)).values
    return CaseState.model_validate(values) if values else None


def _proposal(state: CaseState | None) -> dict | None:
    """The recommendation, or None when the checkpoint predates it.

    A checkpoint is restored field by field rather than revalidated, so one
    written before `queue` and `routing_reason` existed restores a
    `Recommendation` that simply lacks them. Those cases are shown without a
    routing section rather than with an invented one: the rules that would have
    produced it did not exist when the case was decided, and showing a queue
    computed today against a decision made then would be a lie about the record.
    """
    if state is None or state.recommendation is None:
        return None

    rec = state.recommendation
    missing = [f for f in ("queue", "routing_reason") if not hasattr(rec, f)]
    return {
        "verdict": getattr(rec, "verdict", None),
        "reason": getattr(rec, "reason", ""),
        "route": getattr(rec, "route", None),
        "queue": getattr(rec, "queue", None),
        "routing_reason": getattr(rec, "routing_reason", []),
        "unevaluated": getattr(rec, "unevaluated", []),
        "predates_routing": bool(missing),
    }


def _guarantee(case) -> dict | None:
    """The guarantee (보증) on this case, if there is one.

    `CaseGuarantee` holds a *list* — a company can carry several letters — and
    the issuer sits on each row as 제공자, not on the parent. The two CEO
    booleans are carried through because they stand on their own: a 대표이사
    연대보증 ties the owner's personal credit to the company's, which is what the
    bureau's 대표자신용도 is reading, and neither is implied by the amounts.
    """
    g = case.guarantee
    if g is None:
        return None
    return {
        "rows": [
            {
                "provider": row.provider,          # 제공자
                "kind": row.kind,                  # 보증내역
                "beneficiary": row.beneficiary or "—",
                "amount": won(row.amount),
            }
            for row in g.guarantees
        ],
        "total": won(g.total) if g.total is not None else None,
        "coverage_ratio": (
            f"{g.coverage_ratio:.0%}" if g.coverage_ratio is not None else None
        ),
        "verified": g.letter_verified,
        "ceo_personal_guarantee": g.ceo_personal_guarantee,
        "ceo_collateral": g.ceo_collateral,
        "note": g.note or "",
    }


def _summary(case) -> dict:
    """The loan itself — what is being asked for, by whom, against what.

    The first screen showed the verdict machinery and not the application, which
    is the wrong way round: an analyst cannot weigh a flag without knowing the
    amount it is a flag on.
    """
    app, corp, cb = case.application, case.corp, case.cb
    latest = max((s.fy for s in case.fin.statements), default=None)

    return {
        "amount": won(app.amount),
        "purpose": app.purpose,
        "tenor": f"{app.tenor_months} months",
        "loan_type": app.loan_type or "—",
        "request_type": app.request_type or "—",
        "grade": cb.corp_grade,
        "ceo_grade": f"{cb.ceo_grade} of 10",
        "age": f"{corp.years_in_business:g} years" if corp.years_in_business else "—",
        "industry": corp.industry_code or "—",
        "purpose_text": corp.business_purpose or "",
        "arrears": won(case.tax.arrears_amount) if case.tax.arrears_flag else "none",
        "ceo_overdue": (
            f"{cb.ceo_delinquency.max_overdue_days} days, "
            f"{won(cb.ceo_delinquency.overdue_amount)}"
            if cb.ceo_delinquency.is_delinquent else "none"
        ),
        "existing": won(case.exposure.existing_total),
        "group": won(case.exposure.group_total),
        "cap_single": won(case.exposure.caps.single_borrower),
        "cap_group": won(case.exposure.caps.group),
        "latest_fy": latest,
    }


def _statements(case) -> list[dict]:
    """One row per fiscal year, newest first — the figures every ratio divides."""
    # The VAT tax base (과세표준) is filed per tax period (제1기, 제2기), so a
    # fiscal year is the sum of its periods — the same rule V-24 applies.
    vat: dict[int, int] = {}
    for period in case.fin.vat_revenue:
        value = scaled(period.revenue)
        if value is not None:
            vat[period.fy] = vat.get(period.fy, 0) + value
    rows = []
    for s in sorted(case.fin.statements, key=lambda s: s.fy, reverse=True):
        bal, inc = s.balance_sheet, s.income_statement
        rows.append({
            "fy": s.fy,
            "revenue": scaled(inc.revenue),
            "vat_revenue": vat.get(s.fy),
            "operating_income": scaled(inc.operating_income),
            "interest_expense": scaled(inc.interest_expense),
            "liabilities": scaled(bal.total_liabilities),
            "equity": scaled(bal.total_equity),
        })
    return rows


def _collateral(case) -> list[dict]:
    """What is securing the loan, if anything."""
    return [
        {
            "kind": row.kind,
            "appraised": won(row.appraised_value),
            "ratio": f"{row.recognition_ratio:.0%}" if row.recognition_ratio is not None else "not set",
            "liens": won(row.senior_liens),
        }
        for row in (case.collateral or [])
    ]


# How each derived value reads. Keyed by name because the unit is a property of
# the variable, not of the number: `headroom` and `debt_ratio` are both floats
# and only one of them is 원.
UNITS = {
    "debt_ratio": "percent",
    "revenue_trend": "percent",
    "vat_gap": "percent_by_fy",
    "interest_coverage": "times",
    "recognized_value": "won",
    "headroom": "won",
}


def _derived_rows(derived: dict) -> list[dict]:
    """The calculated values, formatted as an analyst reads them.

    A headroom printed `-3850000000.0` makes the reader count digits to find out
    whether it is 38억 or 385억, which is exactly the error the figure exists to
    prevent.
    """
    rows = []
    for layer, members in derived.items():
        for name, member in members.items():
            value, unit = member["value"], UNITS.get(name)
            if value is None:
                shown = None
            elif unit == "won":
                shown = won(value)
            elif unit == "percent":
                shown = f"{value:,.2f}%"
            elif unit == "times":
                shown = f"{value:,.2f}×"
            elif unit == "percent_by_fy" and isinstance(value, dict):
                shown = "  ".join(f"FY{fy} {pct:,.1f}%" for fy, pct in sorted(value.items(), reverse=True))
            else:
                shown = f"{value}"
            rows.append({
                "name": f"{layer}.{name}",
                "value": shown,
                "reason": member.get("reason") or "",
            })
    return rows


def _case_ids() -> list[str]:
    return sorted(p.name for p in CASES.iterdir() if p.name.startswith("C-"))


def _status(case_id: str) -> tuple[str, str]:
    """Where this case stands, as (code, words for the analyst).

    Read from the checkpoint rather than stored anywhere: the graph's own
    suspension *is* the status, and a second copy of it would be a second thing
    that could be wrong.
    """
    pending = _pending(case_id)
    if pending is not None:
        return ("gate", "awaiting decision") if pending["kind"] == "gate" else (
            "inputs",
            "needs bank figures",
        )
    past = history(CASES / case_id)
    if past:
        return "decided", f"decided — {past[-1].outcome}"
    return "new", "not yet run"


@app.get("/")
def index(request: Request, who: str = Depends(analyst)):
    rows = []
    for case_id in _case_ids():
        code, words = _status(case_id)
        state = _state(case_id) if code != "new" else None
        case = state.case if state else None
        rows.append({
            "id": case_id,
            "code": code,
            "words": words,
            "company": case.corp.corp_name if case else "—",
            "amount": won(case.application.amount) if case else "—",
            "flags": len(state.flags) if state else None,
            "verdict": (_proposal(state) or {}).get("verdict"),
            "queue": (_proposal(state) or {}).get("queue"),
            "checks": events.verification(case_id),
        })

    waiting = sum(1 for r in rows if r["code"] in ("gate", "inputs"))
    return templates.TemplateResponse(
        request, "cases.html", {"rows": rows, "who": who, "waiting": waiting}
    )


@app.post("/cases/{case_id}/open")
def open_case(case_id: str, who: str = Depends(analyst)):
    """Run the case up to its first interrupt. Never re-runs a decided case.

    Re-running rebuilds the case from the file, which discards the bank figures
    the analyst supplied mid-run and asks for them again — so a decided case is
    shown as it was left.
    """
    if case_id not in _case_ids():
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no such case: {case_id}")

    if _pending(case_id) is None and not history(CASES / case_id):
        GRAPH.invoke({"case_dir": CASES / case_id, "asked": False},
                     config=_config(case_id))

    return RedirectResponse(f"/cases/{case_id}", status.HTTP_303_SEE_OTHER)


def _review_context(case_id: str, who: str) -> dict:
    pending = _pending(case_id)
    past = history(CASES / case_id)
    code, words = _status(case_id)
    state = _state(case_id)
    case = state.case if state else None

    return {
            "case_id": case_id,
            "who": who,
            "code": code,
            "words": words,
            "payload": pending,
            "summary": _summary(case) if case else None,
            "statements": _statements(case) if case else [],
            "collateral": _collateral(case) if case else [],
            "guarantee": _guarantee(case) if case else None,
            "recommendation": _proposal(state),
            "flags": [f.model_dump() for f in state.flags] if state else [],
            "derived": _derived_rows(state.derived.model_dump()) if state and state.derived else [],
            "history": [d.model_dump() for d in past],
            "outcomes": OUTCOMES,
            "checks": events.verification(case_id),
            "errors": {},
            "entered": {},
    }


@app.get("/cases/{case_id}")
def review(case_id: str, request: Request, who: str = Depends(analyst)):
    if case_id not in _case_ids():
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no such case: {case_id}")

    context = _review_context(case_id, who)
    if context["code"] == "gate":
        events.record(who, case_id, "case_opened")

    return templates.TemplateResponse(request, "review.html", context)


@app.post("/cases/{case_id}/inputs")
def supply_inputs(
    case_id: str,
    request: Request,
    who: str = Depends(analyst),
    ratios: str = Form(""),
    cap_single: str = Form(""),
    cap_single_unit: str = Form("억"),
    cap_group: str = Form(""),
    cap_group_unit: str = Form("억"),
):
    """Answer the mid-run request for the bank's own figures.

    Blank stays blank. A recognition ratio (담보인정비율) left empty abstains the
    collateral value and a lending limit (여신한도) left empty abstains its own
    headroom — an unknown limit is not an unlimited one, so nothing here
    defaults to a permissive number.

    An amount that cannot be read stops the form rather than being coerced. The
    browser already shows the figure back in both units as it is typed; by the
    time it reaches here, anything unreadable is a real mistake and guessing at
    it would put a wrong limit into a regulatory check.
    """
    # `decide` has always refused a case that is not at the gate; this one did
    # not refuse a case that is not waiting for figures, so a stale form posted
    # against a case already past the question resumed the *gate* interrupt with
    # a payload that is not a decision.
    pending = _pending(case_id)
    if pending is None or pending["kind"] != "inputs":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{case_id} is not waiting for the bank's figures",
        )

    errors: dict[str, str] = {}

    pairs: dict[str, float] = {}
    for entry in ratios.split(","):
        if "=" not in entry:
            if entry.strip():
                errors["ratios"] = (
                    f"“{entry.strip()}” has no kind — write it as 부동산=0.60"
                )
            continue
        kind, value = entry.split("=", 1)
        try:
            ratio = parse_ratio(value)
        except ValueError as bad:
            errors["ratios"] = str(bad)
            continue
        if ratio is not None:
            pairs[kind.strip()] = ratio

    # Two names for one thing: the contract calls them `single_borrower` and
    # `group`, the form calls them `cap_single` and `cap_group`. Errors are keyed
    # by the *form* name so they render beside the box that caused them.
    caps: dict[str, int | None] = {}
    for field, cap, raw, unit in (
        ("cap_single", "single_borrower", cap_single, cap_single_unit),
        ("cap_group", "group", cap_group, cap_group_unit),
    ):
        try:
            caps[cap] = parse_won(raw, unit)
        except ValueError as bad:
            errors[field] = str(bad)
            caps[cap] = None

    if errors:
        context = _review_context(case_id, who)
        context["errors"] = errors
        context["entered"] = {
            "ratios": ratios,
            "cap_single": cap_single, "cap_single_unit": cap_single_unit,
            "cap_group": cap_group, "cap_group_unit": cap_group_unit,
        }
        return templates.TemplateResponse(request, "review.html", context,
                                          status_code=status.HTTP_400_BAD_REQUEST)

    answer = {"recognition_ratio": pairs, "caps": caps}
    GRAPH.invoke(Command(resume=answer), config=_config(case_id))
    events.record(who, case_id, "inputs_supplied",
                  ratios=sorted(pairs),
                  caps=[k for k, v in caps.items() if v is not None])

    return RedirectResponse(f"/cases/{case_id}", status.HTTP_303_SEE_OTHER)


@app.post("/cases/{case_id}/decide")
def decide(
    case_id: str,
    who: str = Depends(analyst),
    outcome: str = Form(...),
    note: str = Form(""),
):
    """Record the analyst's decision and resume the graph with it.

    The note is the analyst's own words and is stored unedited. Its *length* goes
    to the event log and its text does not: the decision record is the bank's,
    and the research observation should not quietly become a second copy of it.
    """
    if outcome not in OUTCOMES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"not a decision: {outcome} (expected one of {', '.join(OUTCOMES)})",
        )

    pending = _pending(case_id)
    if pending is None or pending["kind"] != "gate":
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"{case_id} is not waiting at the gate"
        )

    GRAPH.invoke(
        Command(resume=Decision(outcome=outcome, note=note).model_dump()),
        config=_config(case_id),
    )
    events.record(who, case_id, "decision", outcome=outcome, note_length=len(note))

    return RedirectResponse(f"/cases/{case_id}", status.HTTP_303_SEE_OTHER)


@app.post("/cases/{case_id}/events")
def log_event(case_id: str, who: str = Depends(analyst),
              kind: str = Form(...), panel: str = Form("")):
    """One client-side observation — a panel expanded or collapsed.

    The whole reason this application exists rather than the Streamlit one.
    """
    try:
        events.record(who, case_id, kind, panel=panel)
    except ValueError as refused:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(refused)) from refused
    return {"recorded": kind, "panel": panel}
