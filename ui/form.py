"""Case input form — the front door of the pipeline.

Everything here is what no document answers: the loan request, the bureau reply,
납세 상태, 감정평가액, 계열 여신, and 부가세 과세표준. The
statements are on this form now, and that is a change: `agents/dart_financials.py`
used to read them off a filing's own account codes, deterministically and for
free. That path is archived, so every figure a case carries is typed here and
stamped as typed.

Widgets are generated from `CaseInput.model_fields`, so every label, format
explanation, and variable code comes from `agents/schema.py` and cannot drift
from the contract the pipeline validates against.
"""

import json
import sys
from datetime import date
from pathlib import Path
from typing import get_args

import streamlit as st
from annotated_types import Ge, Le
from pydantic import BaseModel, ValidationError

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
sys.path.insert(0, str(REPO_ROOT))

from agents.inventory import CASE_INPUT  # noqa: E402
from agents.schema import (  # noqa: E402
    CORP_GRADE,
    LOAN_TYPE,
    PURPOSE,
    REQUEST_TYPE,
    Application,
    CaseInput,
    CreditBureau,
    Delinquency,
    GuaranteeInput,
    NoFiling,
    TaxStatus,
)

RAW_DIR = REPO_ROOT / "Raw Files"


def note(model: type[BaseModel], name: str) -> str:
    """One field's caption: its code, its path on the case, and its format.

    Read off `Field(...)` rather than written here, so a field that changes its
    meaning changes its own help text.
    """
    field = model.model_fields[name]
    extra = field.json_schema_extra or {}
    code, path = extra.get("code"), extra.get("path")
    stamp = " · ".join(part for part in (code, path) if part and part != "—")
    return f"**{stamp}** — {field.description}" if stamp else (field.description or "")


def bounds(model: type[BaseModel], name: str) -> tuple[int | None, int | None]:
    """A field's ge/le, so the widget refuses what the model would reject."""
    low = high = None
    for constraint in model.model_fields[name].metadata:
        if isinstance(constraint, Ge):
            low = constraint.ge
        elif isinstance(constraint, Le):
            high = constraint.le
    return low, high


# Korean commercial figures run to eleven digits — 175,000,000,000원 is an
# ordinary 주식 감정평가액 in Case2 — and a misplaced zero is invisible in a
# digit string. Naming the scale is what makes it checkable.
SCALES = (
    (1_000_000_000_000, "trillion"),
    (1_000_000_000, "billion"),
    (1_000_000, "million"),
)


def readable(amount: int | float | None) -> str:
    """A 원 amount in words: 1_200_000_000 -> "1.2 billion won".

    Below a million nothing is gained by compressing, so the digits stay
    grouped: "1 thousand won" is harder to read than "1,000 won", not easier.

    Western scale and "won", not 억/조 and 원: a scale word is arithmetic
    rather than domain vocabulary, and mixing 억 into an English sentence reads
    worse than either alone. Field labels still carry the Korean term, since
    that is what the document prints.
    """
    if amount is None:
        return "—"
    size = abs(int(amount))
    sign = "-" if amount < 0 else ""
    for scale, name in SCALES:
        if size >= scale:
            # 1.00 -> "1", 1.20 -> "1.2". Two places is enough to catch an
            # order-of-magnitude slip, which is the only error this is for.
            text = f"{size / scale:,.2f}".rstrip("0").rstrip(".")
            return f"{sign}{text} {name} won"
    return f"{sign}{size:,} won"


def hint(amount: int | float | None) -> None:
    """Echo a 원 field's current value in words, beneath its input.

    Reads the widget's own return value, so it tracks what is being typed. That
    is the whole reason this page is not a `st.form`: inside one a widget's new
    value does not reach the script until submit, and a figure that silently
    lagged the input would be worse than none for the one error it exists to
    catch — a zero too many.
    """
    st.caption(f"= {readable(amount)}")


# The statement lines worth seeing beside 과세표준. 매출액 first: V-24 is the
# gap between it and the 과세표준 typed below, so the two belong on one screen.
# English first with the Korean parenthesised, the way every other label on
# this page reads — the term a filing prints is 매출액, and a reader checking
# the table against the document needs both words.
def money_fields(payload: dict) -> list[tuple[str, int | None]]:
    """Every 원 amount on a filled form, labelled, in the order it was entered.

    Built by walking the payload rather than the widgets so it cannot drift out
    of step with what is actually saved — a field added to the form and missed
    here would simply not appear, which is visible, while one read off a stale
    widget variable would show the wrong number, which is not.
    """
    fields: list[tuple[str, int | None]] = [
        ("Loan amount (신청금액)", payload["application"]["amount"]),
        ("Tax arrears (체납액)", payload["tax"]["arrears_amount"]),
        ("Overdue — company (연체금액)",
         payload["cb"]["corp_delinquency"]["overdue_amount"]),
        ("Overdue — CEO (연체금액)",
         payload["cb"]["ceo_delinquency"]["overdue_amount"]),
    ]
    fields += [
        (f"Appraised value (감정평가액) — {row['kind']}", row["value"])
        for row in payload["appraisals"]
    ]
    fields += [
        (f"VAT-declared revenue (과세표준) — FY{row['fy']}", row["revenue"])
        for row in payload["vat_revenue"]
    ]
    fields.append(("Group exposure (계열 여신)", payload["group_total"]))
    fields.append(
        ("Single-borrower cap (동일인 여신한도)", payload["caps"]["single_borrower"])
    )
    fields.append(("Group cap (동일차주 여신한도)", payload["caps"]["group"]))
    return fields


def money(
    model: type[BaseModel], name: str, label: str, value: int, key: str
) -> int:
    """A 원 amount, bounded by the model and captioned by its own description."""
    low, high = bounds(model, name)
    amount = st.number_input(
        label, min_value=low, max_value=high, value=value, step=1_000_000, key=key
    )
    hint(amount)
    st.caption(note(model, name))
    return int(amount)


def delinquency(label: str, data: dict, key: str) -> dict:
    """One delinquency record — the same three fields for the company and its CEO."""
    st.markdown(f"**{label}**")
    flag = st.checkbox("Delinquent", value=data["is_delinquent"], key=f"{key}_flag")
    left, right = st.columns(2)
    with left:
        days = st.number_input(
            "Max overdue days", min_value=0, value=data["max_overdue_days"],
            key=f"{key}_days",
        )
    with right:
        amount = st.number_input(
            "Overdue amount (원)", min_value=0, value=data["overdue_amount"],
            step=1_000_000, key=f"{key}_amt",
        )
    hint(amount)
    st.caption(note(Delinquency, "overdue_amount"))
    return {
        "is_delinquent": flag,
        "max_overdue_days": int(days),
        "overdue_amount": int(amount),
    }


def blank() -> dict:
    """An empty form, valid enough to render but not to submit."""
    zero = {"is_delinquent": False, "max_overdue_days": 0, "overdue_amount": 0}
    return {
        "corp_name": "", "corp_code": None, "as_of": date.today().isoformat(),
        "application": {"amount": 0, "purpose": "Working Capital Revolving",
                        "tenor_months": 12, "loan_type": None,
                        "request_type": None},
        "cb": {"corp_grade": "BBB", "corp_delinquency": dict(zero),
               "ceo_grade": 6, "ceo_delinquency": dict(zero)},
        "tax": {"arrears_flag": False, "arrears_amount": 0,
                "as_of": date.today().isoformat()},
        "guarantee_letter": None,
        "appraisals": [], "recognition_ratios": [],
        "vat_revenue": [], "group_total": None,
        "caps": {"single_borrower": None, "group": None},
    }


st.set_page_config(page_title="SENTINEL — case input", layout="wide")

cases = sorted(p.name for p in RAW_DIR.glob("*") if p.is_dir())
st.sidebar.title("SENTINEL")
case = st.sidebar.selectbox("Case folder", cases, key="case") if cases else None
st.sidebar.caption(
    "The statements are not on this form. They are read from the filing's own "
    "ACODE tags — typing them would be transcribing a machine-readable file."
)

if case is None:
    st.error(f"No case folders under {RAW_DIR}.")
    st.stop()

# Widget values live in session state and survive a change of case folder: the
# amount typed for one applicant is still in the box when the next one loads,
# and a single click of Save then writes it to the new case's file under the new
# case's name. Nothing downstream could detect that — the figures are all
# individually valid. Reset every widget when the case changes.
#
# Two details, both load-bearing. The selector's own key is kept: a blanket
# `clear()` wipes it too, so the next rerun reverts to the first case, this
# guard fires again, and the app reruns forever. And there is no `st.rerun()` —
# every widget below is created after this point, so it initialises from the new
# case's data on this very run.
if st.session_state.get("_case") != case:
    for stale in [k for k in st.session_state if k != "case"]:
        del st.session_state[stale]
    st.session_state["_case"] = case

path = RAW_DIR / case / CASE_INPUT
data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else blank()

st.title(f"{case} · Credit application")
st.caption(f"`{path.relative_to(REPO_ROOT)}`")

# --- identity: above the rest, because resolving is a round trip -------------
st.subheader("Company")
corp_name = st.text_input("Company name (회사명)", value=data["corp_name"])
st.caption(note(CaseInput, "corp_name"))

corp_code = st.text_input(
    "corp_code — only when the name is ambiguous", value=data.get("corp_code") or ""
)
st.caption(note(CaseInput, "corp_code"))
as_of = st.date_input(
    "Evaluation date (평가기준일)", value=date.fromisoformat(data["as_of"])
)
st.caption(note(CaseInput, "as_of"))

# Not a `st.form`. A form withholds every widget's value until submit, which
# is exactly what stops the 원 figure below each input from tracking what is
# being typed — and an eleven-digit amount is unreadable without it. Nothing
# on this page is expensive to rerun: the DART lookup is behind its own
# button and its result is kept in session state.
left, right = st.columns(2, gap="large")

with left:
    st.subheader("Loan request")
    amount = money(
        Application, "amount", "Amount (원)",
        data["application"]["amount"], "amount",
    )
    purpose = st.selectbox(
        "Purpose (자금용도)", get_args(PURPOSE),
        index=get_args(PURPOSE).index(data["application"]["purpose"]),
    )
    st.caption(note(Application, "purpose"))
    tenor = st.number_input(
        "Tenor (months)", min_value=1, value=data["application"]["tenor_months"]
    )
    st.caption(note(Application, "tenor_months"))

    # Optional on the contract, so "—" has to be a selectable value rather than
    # an empty box: a blank selectbox would save the first member silently.
    loan_types = (None, *get_args(LOAN_TYPE))
    loan_type = st.selectbox(
        "Security type (담보 유형)", loan_types,
        index=loan_types.index(data["application"].get("loan_type")),
        format_func=lambda v: v or "—  not stated",
    )
    st.caption(note(Application, "loan_type"))
    request_types = (None, *get_args(REQUEST_TYPE))
    request_type = st.selectbox(
        "Request type (신청 구분)", request_types,
        index=request_types.index(data["application"].get("request_type")),
        format_func=lambda v: v or "—  not stated",
    )
    st.caption(note(Application, "request_type"))

    st.subheader("Credit bureau (KED / NICE)")
    grades = get_args(CORP_GRADE)
    corp_grade = st.selectbox(
        "Corporate grade (기업신용등급)", grades,
        index=grades.index(data["cb"]["corp_grade"]),
    )
    st.caption(note(CreditBureau, "corp_grade"))
    ceo_low, ceo_high = bounds(CreditBureau, "ceo_grade")
    ceo_grade = st.number_input(
        "CEO credit grade (개인신용등급) — 1 is best", min_value=ceo_low,
        max_value=ceo_high, value=data["cb"]["ceo_grade"],
    )
    st.caption(note(CreditBureau, "ceo_grade"))
    corp_delinq = delinquency(
        "Corporate delinquency", data["cb"]["corp_delinquency"], "corp"
    )
    ceo_delinq = delinquency(
        "CEO delinquency", data["cb"]["ceo_delinquency"], "ceo"
    )

    st.subheader("Tax status")
    arrears_flag = st.checkbox("In arrears (체납)", value=data["tax"]["arrears_flag"])
    st.caption(note(TaxStatus, "arrears_flag"))
    arrears_amount = st.number_input(
        "Arrears amount (원)", min_value=0,
        value=data["tax"]["arrears_amount"], step=1_000_000,
    )
    hint(arrears_amount)
    tax_as_of = st.date_input(
        "Certificate issued", value=date.fromisoformat(data["tax"]["as_of"])
    )

with right:
    st.subheader("Appraised value (감정평가액)")
    st.caption(note(CaseInput, "appraisals"))
    # `senior_liens` shares this table rather than getting its own section: a
    # prior claim (선순위채권) is a fact about the same asset, measured off the
    # same 등기부등본, unlike the recognition ratio below — which is the bank's
    # policy and therefore kept apart.
    appraisals = st.data_editor(
        data["appraisals"] or [{"kind": "부동산", "value": 0, "senior_liens": 0}],
        num_rows="dynamic", width="stretch", key="appraisals",
    )
    # One line for the whole table: a 감정평가액 column is where an
    # order-of-magnitude slip hides best, and a data_editor cell cannot carry a
    # caption of its own. Reads the editor's return value, so it tracks edits.
    if appraisals:
        st.caption(
            " · ".join(
                f"{row['kind']} = {readable(row['value'])}"
                + (f" − 선순위 {readable(row['senior_liens'])}"
                   if row.get("senior_liens") else "")
                for row in appraisals if row.get("kind")
            )
        )

    # Beside the 감정평가서, because both are documents the applicant brings and
    # neither is in a filing. Behind a checkbox: most applications have no
    # 보증서, and an always-visible block of blank guarantor fields reads as
    # something that was forgotten rather than something that does not exist.
    st.subheader("Guarantee letter (보증서)")
    st.caption(note(CaseInput, "guarantee_letter"))
    letter = data.get("guarantee_letter") or {}
    has_letter = st.checkbox("A 보증서 is attached", value=bool(letter))

    g_issuer = st.text_input(
        "Issuer (보증기관)", value=letter.get("issuer") or "",
        disabled=not has_letter,
    )
    st.caption(note(GuaranteeInput, "issuer"))
    g_kind = st.text_input(
        "Guaranteed (보증내역)", value=letter.get("kind") or "대출보증",
        disabled=not has_letter,
    )
    g_letter_id = st.text_input(
        "Letter number (보증서번호)", value=letter.get("letter_id") or "",
        disabled=not has_letter,
    )
    g_amount = st.number_input(
        "Guaranteed amount (보증금액, 원)", min_value=0,
        value=int(letter.get("amount") or 0), step=1_000_000,
        disabled=not has_letter,
    )
    hint(g_amount if has_letter else None)
    st.caption(note(GuaranteeInput, "amount"))
    has_coverage = st.checkbox(
        "Coverage ratio (보증비율) stated",
        value=letter.get("coverage_ratio") is not None, disabled=not has_letter,
    )
    g_coverage = st.number_input(
        "보증비율", min_value=0.0, max_value=1.0,
        value=float(letter.get("coverage_ratio") or 0.0), step=0.01,
        format="%.2f", disabled=not (has_letter and has_coverage),
    )
    st.caption(note(GuaranteeInput, "coverage_ratio"))

    # Three states, not two: None is "nobody checked" and must stay reachable,
    # since stage 1 verification is not built and False would assert a check
    # that ran and failed.
    verified_options = (None, True, False)
    g_verified = st.selectbox(
        "Verified with the issuer?", verified_options,
        index=verified_options.index(letter.get("verified")),
        format_func=lambda v: {None: "—  not checked", True: "yes", False: "no"}[v],
        disabled=not has_letter,
    )
    st.caption(note(GuaranteeInput, "verified"))

    # Its own section, deliberately not extra columns on the appraisal
    # editor. An appraisal is what an appraiser measured about the asset; a
    # recognition ratio is what the bank decided to lend against it. Two
    # authorities, so the form keeps them visibly apart.
    st.subheader("Collateral recognition (담보인정비율) — bank input")
    st.caption(note(CaseInput, "recognition_ratios"))
    recognition_ratios = st.data_editor(
        data.get("recognition_ratios") or [{"kind": "부동산", "ratio": 0.0}],
        num_rows="dynamic", width="stretch", key="ratios",
        column_config={
            "ratio": st.column_config.NumberColumn(
                "ratio", min_value=0.0, max_value=1.0, step=0.01, format="%.2f",
            ),
        },
    )

    # Every figure below is typed. The paths that read a 감사보고서's ACODE tags
    # and resolved a company against DART are archived, so this block is not a
    # fallback any more — it is the only way financials reach a case. It renders
    # unconditionally for the same reason.
    manual = data.get("no_filing") or {}
    st.subheader("Company figures (no filing) — typed")
    st.caption(note(CaseInput, "no_filing"))

    nf_reg = st.text_input(
        "사업자등록번호 (V-04)", value=manual.get("reg_number") or "",
    )
    st.caption(note(NoFiling, "reg_number"))
    nf_industry = st.text_input(
        "Industry code (업종코드, V-05)", value=manual.get("industry_code") or "",
    )
    st.caption(note(NoFiling, "industry_code"))
    nf_purpose = st.text_area(
        "Business purpose (사업목적)", value=manual.get("business_purpose") or "",
        height=80,
    )
    st.caption(note(NoFiling, "business_purpose"))
    nf_years = st.number_input(
        "Business age (업력, V-06) in years", min_value=0.0,
        value=float(manual.get("years_in_business") or 0.0), step=0.1,
    )
    st.caption(note(NoFiling, "years_in_business"))
    nf_existing = st.number_input(
        "Existing borrowings (기존 여신, V-17) in 원", min_value=0,
        value=int(manual.get("existing_total") or 0), step=1_000_000,
    )
    hint(nf_existing)
    st.caption(note(NoFiling, "existing_total"))

    st.markdown("**Statements (V-07)** — one row per fiscal year")
    nf_statements = st.data_editor(
        manual.get("statements")
        or [{"fy": date.today().year - 1, "revenue": 0,
             "total_liabilities": 0, "total_equity": 0,
             "operating_income": 0, "interest_expense": 0}],
        num_rows="dynamic", width="stretch", key="no_filing_statements",
    )
    st.caption(note(NoFiling, "statements"))
    st.subheader("VAT-declared revenue (과세표준)")
    st.caption(note(CaseInput, "vat_revenue"))
    vat = st.data_editor(
        data["vat_revenue"] or [{"fy": date.today().year - 1, "revenue": 0}],
        num_rows="dynamic", width="stretch", key="vat",
    )
    if vat:
        st.caption(
            " · ".join(
                f"FY{row['fy']} = {readable(row['revenue'])}"
                for row in vat if row.get("fy")
            )
        )

    st.subheader("Group exposure (계열 여신)")
    has_group = st.checkbox("Has group exposure", value=data["group_total"] is not None)
    group_total = st.number_input(
        "Group total (원)", min_value=0, value=data["group_total"] or 0,
        step=1_000_000, disabled=not has_group,
    )
    hint(group_total if has_group else None)
    st.caption(note(CaseInput, "group_total"))

    # Two caps, so two number inputs rather than a data editor — the set is
    # fixed by 은행법 제35조, not open-ended like 담보 종류.
    st.subheader("Lending limits (여신한도) — bank input")
    st.caption(note(CaseInput, "caps"))
    has_sb = st.checkbox(
        "Single-borrower cap known", value=data.get("caps", {}).get("single_borrower") is not None
    )
    single_borrower_cap = st.number_input(
        "동일인 여신한도 (원)", min_value=0,
        value=(data.get("caps", {}).get("single_borrower") or 0),
        step=1_000_000_000, disabled=not has_sb,
    )
    hint(single_borrower_cap if has_sb else None)
    has_grp = st.checkbox(
        "Group cap known", value=data.get("caps", {}).get("group") is not None
    )
    group_cap = st.number_input(
        "동일차주(계열) 여신한도 (원)", min_value=0,
        value=(data.get("caps", {}).get("group") or 0),
        step=1_000_000_000, disabled=not has_grp,
    )
    hint(group_cap if has_grp else None)

submitted = st.button("Save", width="stretch", type="primary")

if submitted:
    payload = {
        "corp_name": corp_name,
        "corp_code": corp_code or None,
        "as_of": as_of.isoformat(),
        "application": {
            "amount": amount, "purpose": purpose, "tenor_months": int(tenor),
            "loan_type": loan_type, "request_type": request_type,
        },
        "cb": {
            "corp_grade": corp_grade, "corp_delinquency": corp_delinq,
            "ceo_grade": int(ceo_grade), "ceo_delinquency": ceo_delinq,
        },
        "tax": {
            "arrears_flag": arrears_flag, "arrears_amount": int(arrears_amount),
            "as_of": tax_as_of.isoformat(),
        },
        # Always written: there is no other source of financials now.
        "no_filing": {
            "reg_number": nf_reg or None,
            "industry_code": nf_industry or None,
            "business_purpose": nf_purpose.strip() or None,
            "years_in_business": float(nf_years) or None,
            "existing_total": int(nf_existing) or None,
            "statements": [
                {k: (int(v) if v is not None else None) for k, v in row.items()}
                for row in nf_statements if row.get("fy")
            ],
        },
        "guarantee_letter": {
            "issuer": g_issuer, "kind": g_kind,
            "letter_id": g_letter_id or None, "amount": int(g_amount),
            "coverage_ratio": float(g_coverage) if has_coverage else None,
            "verified": g_verified,
        } if has_letter and g_issuer else None,
        "appraisals": [
            {**row, "senior_liens": int(row.get("senior_liens") or 0)}
            for row in appraisals if row.get("kind")
        ],
        "recognition_ratios": [
            dict(row) for row in recognition_ratios if row.get("kind")
        ],
        "vat_revenue": [dict(row) for row in vat if row.get("fy")],
        "group_total": int(group_total) if has_group else None,
        "caps": {
            "single_borrower": int(single_borrower_cap) if has_sb else None,
            "group": int(group_cap) if has_grp else None,
        },
    }

    # Validate before writing. A form that would fail the pipeline must fail
    # here, where the person who can fix it is still looking at it.
    try:
        CaseInput.model_validate(payload)
    except ValidationError as error:
        st.error("Not saved — the form does not satisfy the contract.")
        for problem in error.errors():
            st.write(f"`{'.'.join(str(p) for p in problem['loc'])}` — {problem['msg']}")
    else:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        st.success(f"Saved → `{path.relative_to(REPO_ROOT)}`")

        # Every 원 figure just written, in words. Each input already echoes
        # its own value live; this is the same figures against what actually
        # reached disk, which is where a 감정평가액 that went in ten times too
        # large is still cheap to catch.
        st.markdown("**원 amounts written**")
        st.markdown(
            "\n".join(
                f"- {label} — {readable(value)}"
                for label, value in money_fields(payload)
            )
        )
        st.json(payload)
