"""Case input form — the front door of the pipeline.

Everything here is what no document answers: the loan request, the bureau reply,
납세 상태, 감정평가액, 계열 여신, 부가세 과세표준, and the CRS rating. The
statements are not on this form and must not be — `agents/dart_financials.py`
reads them from the filing's own account codes, deterministically and for free.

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
    CRS_GRADE,
    PURPOSE,
    Application,
    CaseInput,
    CreditBureau,
    Delinquency,
    Rating,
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


def money(
    model: type[BaseModel], name: str, label: str, value: int, key: str
) -> int:
    """A 원 amount, bounded by the model and captioned by its own description."""
    low, high = bounds(model, name)
    amount = st.number_input(
        label, min_value=low, max_value=high, value=value, step=1_000_000, key=key
    )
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
        "application": {"amount": 0, "purpose": "운전자금", "tenor_months": 12},
        "cb": {"corp_grade": "BBB", "corp_delinquency": dict(zero),
               "ceo_grade": 700, "ceo_delinquency": dict(zero)},
        "tax": {"arrears_flag": False, "arrears_amount": 0,
                "as_of": date.today().isoformat()},
        "rating": {"grade": "7", "pd": 0.0, "contributing_factors": [],
                   "as_of": date.today().isoformat()},
        "appraisals": [], "recognition_ratios": [],
        "vat_revenue": [], "group_total": None,
        "caps": {"single_borrower": None, "group": None},
    }


st.set_page_config(page_title="SENTINEL — case input", layout="wide")

cases = sorted(p.name for p in RAW_DIR.glob("*") if p.is_dir())
st.sidebar.title("SENTINEL")
case = st.sidebar.selectbox("Case folder", cases) if cases else None
st.sidebar.caption(
    "The statements are not on this form. They are read from the filing's own "
    "ACODE tags — typing them would be transcribing a machine-readable file."
)

if case is None:
    st.error(f"No case folders under {RAW_DIR}.")
    st.stop()

path = RAW_DIR / case / CASE_INPUT
data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else blank()

st.title(f"{case} · Credit application")
st.caption(f"`{path.relative_to(REPO_ROOT)}`")

# --- identity: outside the form, because resolving is a round trip ------------
st.subheader("Company")
corp_name = st.text_input("Company name (회사명)", value=data["corp_name"])
st.caption(note(CaseInput, "corp_name"))

if st.button("Look up in DART", disabled=not corp_name):
    from agents.dart import fetch_company, find_corp, bare_name

    matches = [c for c in find_corp(bare_name(corp_name), exact=False)
               if bare_name(c.corp_name) == bare_name(corp_name)]
    if not matches:
        st.error(f"no DART company named {corp_name!r}")
    elif len(matches) > 1:
        # resolve_corp refuses to pick, and so does this: a wrong corp_code
        # silently attaches another company's 사업자등록번호 to the case.
        st.warning(f"{len(matches)} companies match — set corp_code to choose:")
        for c in matches:
            st.write(f"`{c.corp_code}` {c.corp_name}")
    else:
        profile = fetch_company(matches[0].corp_code)
        st.success(f"{profile.corp_name} · {profile.reg_number}")
        st.json(profile.model_dump())

corp_code = st.text_input(
    "corp_code — only when the name is ambiguous", value=data.get("corp_code") or ""
)
st.caption(note(CaseInput, "corp_code"))
as_of = st.date_input(
    "Evaluation date (평가기준일)", value=date.fromisoformat(data["as_of"])
)
st.caption(note(CaseInput, "as_of"))

with st.form("case_input"):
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

        st.subheader("Credit bureau (KED / NICE)")
        grades = get_args(CORP_GRADE)
        corp_grade = st.selectbox(
            "Corporate grade (기업신용등급)", grades,
            index=grades.index(data["cb"]["corp_grade"]),
        )
        st.caption(note(CreditBureau, "corp_grade"))
        ceo_grade = st.number_input(
            "CEO credit score (개인신용평점)", min_value=1, max_value=1000,
            value=data["cb"]["ceo_grade"],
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
        tax_as_of = st.date_input(
            "Certificate issued", value=date.fromisoformat(data["tax"]["as_of"])
        )

    with right:
        st.subheader("Appraised value (감정평가액)")
        st.caption(note(CaseInput, "appraisals"))
        appraisals = st.data_editor(
            data["appraisals"] or [{"kind": "부동산", "value": 0}],
            num_rows="dynamic", width="stretch", key="appraisals",
        )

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

        st.subheader("VAT-declared revenue (과세표준)")
        st.caption(note(CaseInput, "vat_revenue"))
        vat = st.data_editor(
            data["vat_revenue"] or [{"fy": date.today().year - 1, "revenue": 0}],
            num_rows="dynamic", width="stretch", key="vat",
        )

        st.subheader("Group exposure (계열 여신)")
        has_group = st.checkbox("Has group exposure", value=data["group_total"] is not None)
        group_total = st.number_input(
            "Group total (원)", min_value=0, value=data["group_total"] or 0,
            step=1_000_000, disabled=not has_group,
        )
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
        has_grp = st.checkbox(
            "Group cap known", value=data.get("caps", {}).get("group") is not None
        )
        group_cap = st.number_input(
            "동일차주(계열) 여신한도 (원)", min_value=0,
            value=(data.get("caps", {}).get("group") or 0),
            step=1_000_000_000, disabled=not has_grp,
        )

        st.subheader("CRS obligor rating")
        crs = get_args(CRS_GRADE)
        crs_grade = st.selectbox(
            "Grade (차주등급)", crs, index=crs.index(data["rating"]["grade"])
        )
        st.caption(note(Rating, "grade"))
        pd_value = st.number_input(
            "PD (부도확률)", min_value=0.0, max_value=1.0,
            value=float(data["rating"]["pd"]), step=0.0001, format="%.4f",
        )
        st.caption(note(Rating, "pd"))
        factors = st.text_area(
            "Contributing factors — one per line",
            value="\n".join(data["rating"]["contributing_factors"]),
        )
        st.caption(note(Rating, "contributing_factors"))
        rating_as_of = st.date_input(
            "As of", value=date.fromisoformat(data["rating"]["as_of"])
        )

    submitted = st.form_submit_button("Save", width="stretch")

if submitted:
    payload = {
        "corp_name": corp_name,
        "corp_code": corp_code or None,
        "as_of": as_of.isoformat(),
        "application": {
            "amount": amount, "purpose": purpose, "tenor_months": int(tenor)
        },
        "cb": {
            "corp_grade": corp_grade, "corp_delinquency": corp_delinq,
            "ceo_grade": int(ceo_grade), "ceo_delinquency": ceo_delinq,
        },
        "tax": {
            "arrears_flag": arrears_flag, "arrears_amount": int(arrears_amount),
            "as_of": tax_as_of.isoformat(),
        },
        "rating": {
            "grade": crs_grade, "pd": float(pd_value),
            "contributing_factors": [f for f in factors.splitlines() if f.strip()],
            "as_of": rating_as_of.isoformat(),
        },
        "appraisals": [dict(row) for row in appraisals if row.get("kind")],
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
        st.json(payload)
