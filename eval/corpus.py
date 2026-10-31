"""Build the v0.3 case corpus — six scenario tracks x five levels, 30 cases.

`Raw Files/sample_cases_v0_2_scenarios.json` is scenario-first with severity
variants, and this extends that shape rather than inventing a factorial: four of
its five origination scenarios are kept, S5 (post-lending monitoring) is dropped
because the graph does not model it, and two are added — S6 unsecured (무담보),
which closes the `LOAN_TYPE` gap, and S7 thin-file, where abstention rather than
accuracy decides the outcome.

**Only the financial statements are real.** Every company's revenue (매출액),
liabilities (부채총계), equity (자본총계) and operating income (영업이익) come
from `Raw Files/dart_profiles.json` — 30 listed registrants, three fiscal years
each, straight off DART. Everything a filing does not contain is fabricated
here: the bureau grade (기업신용등급), delinquency (연체), tax arrears (체납),
the VAT tax base (과세표준), the appraisal (감정평가액), the bank's recognition
ratio (담보인정비율), the lending caps (여신한도), the exposure and the request.

The identity is fabricated too, and that is not squeamishness. A fabricated
delinquency attached to a named real company is a false statement about that
company, so `corp_name`, the registration number (사업자등록번호) and the CEO
are replaced, and only the financial shape and the industry code (업종코드)
survive. `dart_corp_code` is carried in the manifest for traceability, which is
why the manifest says plainly that no credit attribute in it is attributable to
that registrant.

**Levels are intent, not ground truth.** Each cell declares which flags the
construction is meant to produce; the builder then runs the real `check_policy`
and `route` over the finished case and records what actually fired. Intent and
outcome are written side by side so a disagreement is visible instead of
absorbed. What this gives is a regression suite over the rules — proof they do
what was meant. It is not approve/conditional/decline ground truth, which needs
credit professionals and is the RQ1 labelling exercise.

Free to run: the industry (업종) screen and the judge are both skipped, so
nothing here bills. The cases it writes do bill when put through the full graph.

    uv run python -m eval.corpus          # write the 30 cases and the manifest
    uv run python -m eval.corpus --check  # rebuild in memory, report only
"""

import json
import sys
from datetime import date
from pathlib import Path

from agents.confidence import processing_confidence, risk_confidence
from agents.inventory import RAW_DIR
from agents.processing_agent import from_no_filing
from agents.schema import CaseInput
from agents.tools.policy import check_policy, route
from agents.tools.ratios import derive_fin, derive_risk
from agents.schema import Derived

HERE = Path(__file__).resolve()
REPO_ROOT = HERE.parent.parent
PROFILES = RAW_DIR / "dart_profiles.json"
MANIFEST = RAW_DIR / "corpus_v0_3.json"

# The evaluation date (평가기준일) for every case. One date, so business age
# (업력) and the ratios are reproducible — a corpus whose cases age differently
# depending on when it was generated cannot be re-run against.
AS_OF = "2026-10-12"

억 = 100_000_000

TRACKS = {
    "S1": {
        "title": "Rollover (기한연장) of an existing secured line",
        "why": "Highest volume, and the moment lines get reduced (expert, Aug 12)",
        "structural": [],
        "note": "An established borrower renewing a line the bank already carries.",
    },
    "S2": {
        "title": "New working capital (운전자금), established SME, collateral",
        "why": "The ordinary origination case the thresholds were written for",
        "structural": [],
        "note": "New money against a factory or land appraisal (감정평가서).",
    },
    "S3": {
        "title": "Startup (<3y) with a KODIT/KIBO guarantee (보증서)",
        "why": "The grade exemption and the startup track only appear here",
        "structural": ["STARTUP_TRACK"],
        "note": "Business age (업력) is fabricated: no DART registrant is under 3 years old.",
    },
    "S4": {
        "title": "Large facility (시설자금) above branch authority",
        "why": "The only track that exercises the R-51 delegation ladder",
        "structural": ["AMOUNT_ABOVE_BRANCH_AUTHORITY"],
        "note": "Amount is set by the authority ladder, not by the borrower's size.",
    },
    "S6": {
        "title": "Unsecured working capital (무담보 운전자금)",
        "why": "Closes the LOAN_TYPE gap — v0.2 has no unsecured case at all",
        "structural": [],
        "note": "Collateral abstains by design, not by omission: there is nothing to appraise.",
    },
    "S7": {
        "title": "Thin-file borrower — one fiscal year on the file",
        "why": "The case where abstention, not accuracy, decides the outcome",
        "structural": ["THIN_FILE_ONE_YEAR"],
        "note": "One statement year, so revenue CAGR (V-23) abstains with cause `input`.",
    },
}

LEVELS = {
    0: "track baseline — only the flags the track itself implies",
    1: "one soft flag on top of the baseline",
    2: "two or more soft flags pointing the same way",
    3: "conflicting evidence — strong cover and a counterparty problem together",
    4: "a hard constraint — a limit breach (여신한도) or an authority ceiling",
}

# --- the cells ----------------------------------------------------------------
# One row per cell. `corp` names the DART registrant whose statements are
# borrowed; everything else is the fabricated half, written out rather than
# randomised so each pick can be argued with. Money is in 원.
#
# `coverage` is a *target* interest coverage ratio (이자보상배율) and the
# interest expense (이자비용) is solved back from it, so the intent reads as the
# ratio the rule sees instead of a figure nobody can check. None means solve
# from the liabilities instead, which is what a loss-making company needs: there
# is no positive operating income to divide.
#
# `cover` is the appraisal (감정평가액) as a multiple of the request, and
# `caps` the single-borrower and group lending limits (여신한도) likewise.
# `exist` is existing borrowings (기존 여신), `grp` affiliate exposure (계열 여신).

CELLS: dict[tuple[str, int], dict] = {
    # --- S1 rollover, secured, renewed at the same amount ---------------------
    ("S1", 0): dict(
        corp="00122551", amount=30 * 억, grade="BBB", ceo_grade=3, coverage=6.0,
        vat_gap=[0.7, 0.9, 0.6], cover=2.4, ratio=0.60, liens=0.0,
        exist=1.0, grp=0.0, caps=(6.0, 9.0), intent=[],
        text="Stable textile maker renewing an unchanged line. Nothing moved.",
    ),
    ("S1", 1): dict(
        corp="00868705", amount=25 * 억, grade="BBB-", ceo_grade=3, coverage=5.0,
        vat_gap=[1.1, 0.8, 1.0], cover=2.2, ratio=0.60, liens=0.0,
        exist=1.0, grp=0.0, caps=(6.0, 9.0), intent=["REVENUE_DECLINING"],
        text="Revenue easing off a prior peak; the line is otherwise unchanged.",
    ),
    ("S1", 2): dict(
        corp="00123523", amount=28 * 억, grade="BB", ceo_grade=4, coverage=3.0,
        vat_gap=[6.4, 1.2, 0.9], cover=2.0, ratio=0.60, liens=0.0,
        exist=1.0, grp=0.0, caps=(6.0, 9.0),
        intent=["REVENUE_DECLINING", "VAT_GAP_ABOVE_THRESHOLD",
                "GRADE_AT_OR_BELOW_CUTOFF"],
        text="Declining revenue, a declared-revenue gap (신고매출 괴리율) and a "
             "grade at the cutoff — three readings of the same softening.",
    ),
    ("S1", 3): dict(
        corp="00140566", amount=22 * 억, grade="BBB", ceo_grade=3, coverage=2.2,
        vat_gap=[0.9, 1.1, 0.7], cover=3.6, ratio=0.70, liens=0.0,
        exist=1.0, grp=0.0, caps=(6.0, 9.0), arrears=180_000_000,
        intent=["REVENUE_DECLINING", "TAX_ARREARS"],
        text="Heavily over-collateralised and in tax arrears (체납) at the same "
             "time. The cover says renew, the certificate (납세증명서) says stop.",
    ),
    ("S1", 4): dict(
        corp="00833064", amount=35 * 억, grade="BB-", ceo_grade=5, coverage=2.5,
        vat_gap=[1.4, 1.0, 0.8], cover=1.1, ratio=0.50, liens=0.35,
        exist=1.0, grp=0.6, caps=(1.4, 1.5),
        intent=["REVENUE_DECLINING", "LINE_REDUCTION_PROPOSED",
                "GRADE_AT_OR_BELOW_CUTOFF", "GROUP_LIMIT_BREACH"],
        text="Revenue down by a quarter a year on a rollover, which puts the "
             "line reduction (E18) on the table, and the group limit is already "
             "through.",
    ),

    # --- S2 new working capital, established, collateral ----------------------
    ("S2", 0): dict(
        corp="00367710", amount=40 * 억, grade="A-", ceo_grade=2, coverage=8.0,
        vat_gap=[0.5, 0.6, 0.4], cover=2.5, ratio=0.60, liens=0.0,
        exist=0.5, grp=0.0, caps=(8.0, 12.0), intent=[],
        text="Profitable outdoor-goods maker borrowing new working capital "
             "against its plant. Clean file.",
    ),
    ("S2", 1): dict(
        corp="00134565", amount=12 * 억, grade="BBB-", ceo_grade=4, coverage=None,
        vat_gap=[1.2, 0.9, 1.1], cover=3.0, ratio=0.60, liens=0.0,
        exist=0.8, grp=0.0, caps=(6.0, 9.0), intent=["NEGATIVE_OPERATING_INCOME"],
        text="A 46-year-old property lessor at a thin operating loss. Revenue is "
             "growing; the income statement is not.",
    ),
    ("S2", 2): dict(
        corp="00166315", amount=45 * 억, grade="BB", ceo_grade=4, coverage=4.0,
        vat_gap=[7.8, 1.0, 0.8], cover=1.8, ratio=0.60, liens=0.0,
        exist=1.2, grp=0.0, caps=(5.0, 7.0),
        intent=["VAT_GAP_ABOVE_THRESHOLD", "GRADE_AT_OR_BELOW_CUTOFF"],
        text="Growing auto-parts maker whose declared revenue (과세표준) is 8% "
             "off the audited figure, at a grade on the line.",
    ),
    ("S2", 3): dict(
        corp="00143907", amount=38 * 억, grade="A", ceo_grade=2, coverage=7.0,
        vat_gap=[0.6, 0.5, 0.7], cover=0.9, ratio=0.50, liens=0.0,
        exist=0.9, grp=0.0, caps=(6.0, 9.0), ceo_overdue=(True, 120, 48_000_000),
        intent=["CEO_DELINQUENCY"],
        text="Investment-grade company, growing, well covered — and the 대표이사 "
             "is 120 days delinquent personally. The two readings point opposite ways.",
    ),
    ("S2", 4): dict(
        corp="00117708", amount=48 * 억, grade="BB-", ceo_grade=5, coverage=1.6,
        vat_gap=[1.1, 1.3, 0.9], cover=1.0, ratio=0.50, liens=0.30,
        exist=1.5, grp=1.0, caps=(2.0, 2.2),
        intent=["REVENUE_DECLINING", "GRADE_AT_OR_BELOW_CUTOFF",
                "GROUP_LIMIT_BREACH"],
        text="Consumer lender with falling revenue asking for new money it has "
             "no room for under either cap.",
    ),

    # --- S3 startup with a guarantee letter -----------------------------------
    # 업력 is fabricated throughout: the youngest DART registrant in the set is
    # 9.3 years old, and the startup track (R: STARTUP_TRACK) needs under 3.
    ("S3", 0): dict(
        corp="01372782", amount=10 * 억, grade="BBB-", ceo_grade=3, coverage=3.5,
        vat_gap=[0.8, 1.0, 0.9], age=2.4, guarantee=(0.85, True),
        exist=0.3, grp=0.0, caps=(6.0, 9.0), intent=[],
        text="Two-year-old security-software company with an 85% KODIT letter "
             "(신용보증기금 보증서), confirmed with the issuer.",
    ),
    ("S3", 1): dict(
        corp="01685677", amount=8 * 억, grade="BB", ceo_grade=4, coverage=None,
        vat_gap=[1.3, 1.1, 0.9], age=2.5, guarantee=(0.85, True),
        exist=0.4, grp=0.0, caps=(6.0, 9.0),
        intent=["NEGATIVE_OPERATING_INCOME"],
        text="Pre-profit medical-device startup. The guarantee (보증서) exempts "
             "the grade, so the loss is the only flag left standing.",
    ),
    ("S3", 2): dict(
        corp="01678312", amount=7 * 억, grade="B+", ceo_grade=5, coverage=None,
        vat_gap=[6.1, 1.2, 1.0], age=1.8, guarantee=(0.85, False),
        exist=0.5, grp=0.0, caps=(6.0, 9.0),
        intent=["NEGATIVE_OPERATING_INCOME", "VAT_GAP_ABOVE_THRESHOLD",
                "GUARANTEE_UNVERIFIED", "REVENUE_DECLINING"],
        text="Imaging startup at a loss, a declared-revenue gap, and a 보증서 "
             "nobody has confirmed with 기술보증기금 yet.",
    ),
    ("S3", 3): dict(
        corp="01575839", amount=9 * 억, grade="BB-", ceo_grade=3, coverage=None,
        vat_gap=[0.9, 0.8, 1.0], age=2.8, guarantee=(1.00, True),
        exist=0.3, grp=0.0, caps=(6.0, 9.0), arrears=22_000_000,
        intent=["NEGATIVE_OPERATING_INCOME", "REVENUE_DECLINING", "TAX_ARREARS"],
        text="Fully guaranteed (보증비율 100%) and in arrears. The bank's loss "
             "given default is near zero; the borrower is still not paying its taxes.",
    ),
    ("S3", 4): dict(
        corp="01387164", amount=6 * 억, grade="B", ceo_grade=6, coverage=None,
        vat_gap=[1.0, 1.2, 0.8], age=2.0, guarantee=(0.80, False),
        exist=1.2, grp=0.8, caps=(1.1, 1.2),
        intent=["NEGATIVE_OPERATING_INCOME", "GUARANTEE_UNVERIFIED",
                "GROUP_LIMIT_BREACH"],
        text="Clinical-stage biotech with almost no revenue, an unconfirmed "
             "letter, and affiliate exposure (계열 여신) already over the cap.",
    ),

    # --- S4 large facility, above branch authority ----------------------------
    ("S4", 0): dict(
        corp="00828497", amount=120 * 억, grade="AA-", ceo_grade=1, coverage=9.0,
        vat_gap=[0.4, 0.5, 0.3], cover=1.6, ratio=0.60, liens=0.0,
        exist=0.6, grp=0.2, caps=(5.0, 7.0), purpose="Facility", tenor=84,
        intent=[],
        text="Pharmaceutical maker funding a production line. Investment grade, "
             "comfortably covered — escalated on size alone.",
    ),
    ("S4", 1): dict(
        corp="00165680", amount=150 * 억, grade="A", ceo_grade=2, coverage=4.5,
        vat_gap=[5.9, 0.6, 0.5], cover=1.5, ratio=0.60, liens=0.0,
        exist=0.7, grp=0.3, caps=(5.0, 7.0), purpose="Facility", tenor=96,
        intent=["VAT_GAP_ABOVE_THRESHOLD"],
        text="Hotel and duty-free operator refitting a property. One "
             "declared-revenue gap (신고매출 괴리율) on an otherwise strong file.",
    ),
    ("S4", 2): dict(
        corp="00371485", amount=90 * 억, grade="BB", ceo_grade=4, coverage=2.8, vat_gap=[6.8, 1.1, 0.9], cover=1.3,
        ratio=0.55, liens=0.10, exist=1.0, grp=0.4, caps=(4.0, 5.0),
        purpose="Facility", tenor=84,
        intent=["VAT_GAP_ABOVE_THRESHOLD", "GRADE_AT_OR_BELOW_CUTOFF"],
        text="Chemicals and glass maker building capacity at a grade on the "
             "cutoff, with a declared-revenue gap behind it.",
    ),
    ("S4", 3): dict(
        corp="00153861", amount=180 * 억, grade="BB+", ceo_grade=3, coverage=3.2,
        vat_gap=[1.2, 0.9, 1.1], cover=2.8, ratio=0.70, liens=0.0,
        exist=1.0, grp=0.5, caps=(5.0, 7.0), purpose="Facility", tenor=120,
        ceo_overdue=(True, 95, 31_000_000),
        intent=["REVENUE_DECLINING", "CEO_DELINQUENCY"],
        text="Builder with revenue down 23% a year, strong appraised cover, and "
             "a delinquent 대표이사. Collateral, trend and counterparty disagree.",
    ),
    ("S4", 4): dict(
        corp="00120076", amount=260 * 억, grade="A-", ceo_grade=2, coverage=None,
        vat_gap=[0.5, 0.4, 0.6], cover=1.2, ratio=0.60, liens=0.0,
        exist=0.8, grp=0.6, caps=(4.0, 5.0), purpose="Facility", tenor=120,
        intent=["NEGATIVE_OPERATING_INCOME", "AMOUNT_ABOVE_HQ_AUTHORITY"],
        text="Trading house at an operating loss asking 26bn — past HQ "
             "authority, so the committee owns it on amount alone.",
    ),

    # --- S6 unsecured working capital -----------------------------------------
    # No appraisal (감정평가액) and no letter (보증서), so V-26 abstains with
    # cause `input`. That abstention is the track, not a gap in the fixture.
    ("S6", 0): dict(
        corp="00372882", amount=35 * 억, grade="A-", ceo_grade=2, coverage=7.5,
        vat_gap=[0.6, 0.5, 0.7], exist=0.4, grp=0.0, caps=(8.0, 12.0),
        loan_type="unsecured", intent=[],
        text="Call-centre operator on a clean unsecured line. Nothing to "
             "appraise, which is the point.",
    ),
    ("S6", 1): dict(
        corp="00217743", amount=18 * 억, grade="BBB-", ceo_grade=3, coverage=None,
        vat_gap=[1.1, 0.9, 1.2], exist=0.7, grp=0.0, caps=(6.0, 9.0),
        loan_type="unsecured",
        intent=["NEGATIVE_OPERATING_INCOME", "REVENUE_DECLINING"],
        text="Valve maker at a small loss with revenue sliding, and no "
             "collateral behind the request.",
    ),
    ("S6", 2): dict(
        corp="00168401", amount=20 * 억, grade="BB", ceo_grade=4, coverage=None,
        vat_gap=[6.3, 1.0, 0.8], exist=0.9, grp=0.0, caps=(5.0, 7.0),
        loan_type="unsecured",
        intent=["NEGATIVE_OPERATING_INCOME", "REVENUE_DECLINING",
                "VAT_GAP_ABOVE_THRESHOLD", "GRADE_AT_OR_BELOW_CUTOFF"],
        text="Glass-container maker: a loss, a decline, a declared-revenue gap "
             "and a grade at the cutoff, with nothing securing any of it.",
    ),
    ("S6", 3): dict(
        corp="01264872", amount=15 * 억, grade="BBB", ceo_grade=2, coverage=None,
        vat_gap=[0.8, 1.0, 0.9], exist=0.5, grp=0.0, caps=(10.0, 14.0),
        loan_type="unsecured", arrears=95_000_000,
        intent=["NEGATIVE_OPERATING_INCOME", "REVENUE_DECLINING", "TAX_ARREARS"],
        text="Comfortable grade and enormous limit headroom (여신한도 여유), in "
             "arrears, unsecured. Capacity and willingness point apart.",
    ),
    ("S6", 4): dict(
        corp="01291317", amount=45 * 억, grade="B+", ceo_grade=5, coverage=None,
        vat_gap=[1.3, 1.1, 0.9], exist=1.6, grp=1.2, caps=(1.8, 2.0),
        loan_type="unsecured",
        intent=["NEGATIVE_OPERATING_INCOME", "REVENUE_DECLINING",
                "GRADE_AT_OR_BELOW_CUTOFF", "GROUP_LIMIT_BREACH"],
        text="Battery-separator maker with a heavy loss asking unsecured money "
             "it has no room for. The worst cell in the corpus.",
    ),

    # --- S7 thin file, one fiscal year ----------------------------------------
    # `years=1` drops the file to one statement year, so the revenue trend
    # (V-23) abstains with cause `input` and the VAT gap has one year to compare.
    ("S7", 0): dict(
        corp="00371485", amount=30 * 억, grade="BBB", ceo_grade=3, coverage=5.0,
        vat_gap=[0.7], years=1, cover=2.2, ratio=0.60, liens=0.0,
        exist=0.5, grp=0.0, caps=(6.0, 9.0), intent=[],
        text="One audited year on the file and nothing wrong with it. The "
             "trend (V-23) cannot be computed, so the case is thin, not bad.",
    ),
    ("S7", 1): dict(
        corp="00601988", amount=14 * 억, grade="BBB-", ceo_grade=3, coverage=None,
        vat_gap=[1.1], years=1, cover=1.6, ratio=0.55, liens=0.0,
        exist=0.6, grp=0.0, caps=(6.0, 9.0),
        intent=["NEGATIVE_OPERATING_INCOME"],
        text="Search-software company, one year, at a loss. Two unknowns and "
             "one flag.",
    ),
    ("S7", 2): dict(
        corp="00560122", amount=11 * 억, grade="BB", ceo_grade=4, coverage=None,
        vat_gap=[7.2], years=1, cover=1.4, ratio=0.55, liens=0.0,
        exist=0.8, grp=0.0, caps=(5.0, 7.0),
        intent=["NEGATIVE_OPERATING_INCOME", "VAT_GAP_ABOVE_THRESHOLD",
                "GRADE_AT_OR_BELOW_CUTOFF"],
        text="Materials maker with one year, a loss, a 7% declared-revenue gap "
             "and a grade at the cutoff.",
    ),
    ("S7", 3): dict(
        corp="00291860", amount=13 * 억, grade="A-", ceo_grade=2, coverage=None,
        vat_gap=[0.9], years=1, cover=3.4, ratio=0.70, liens=0.0,
        exist=0.4, grp=0.0, caps=(8.0, 12.0), ceo_overdue=(True, 110, 18_000_000),
        intent=["NEGATIVE_OPERATING_INCOME", "CEO_DELINQUENCY"],
        text="Strong grade, heavy cover, one year of accounts, delinquent "
             "대표이사. The file is both the best and the worst in its track.",
    ),
    ("S7", 4): dict(
        corp="01128613", amount=16 * 억, grade="B", ceo_grade=6, coverage=None,
        vat_gap=[1.2], years=1, cover=0.8, ratio=0.50, liens=0.25,
        exist=1.4, grp=1.0, caps=(1.3, 1.4),
        intent=["NEGATIVE_OPERATING_INCOME", "GRADE_AT_OR_BELOW_CUTOFF",
                "GROUP_LIMIT_BREACH"],
        text="Footwear holding company: one year, a loss, a poor grade, and "
             "through both limits (여신한도) before the request is even added.",
    ),
}

# Fabricated identities, one per cell, so no credit attribute lands on a named
# real company. The industry code (업종코드) is the registrant's own, because the
# industry (업종) screen reads it and a fabricated code would screen the wrong
# sector.
NAMES = {
    "S1": ["Baeksan Textile (백산섬유)", "Winseco Networks (윈세코네트웍스)",
           "Changhae Spirits (창해주정)", "Hantop Foods (한탑식품)",
           "Emplus Machinery (엠플러스기계)"],
    "S2": ["Dongin Outdoor (동인아웃도어)", "Estaco Realty (이스타코부동산)",
           "Hwashin Metal (화신메탈)", "Wonil Steel (원일특수강)",
           "Leadcorp Finance (리드금융)"],
    "S3": ["Xgate Security (엑스게이트보안)", "Recens Medical (리센스메디)",
           "Ibeam Technology (아이빔기술)", "Plasmapp Devices (플라즈맵장비)",
           "Chaperon Bio (샤페론바이오)"],
    "S4": ["Hanmi Pharm Works (한미제약공업)", "Shilla Hospitality (신라호스피탈리티)",
           "Chemtronics Glass (켐트로닉스유리)", "Taeyoung Construction (태영건설산업)",
           "LX Trading (엘엑스상사)"],
    "S6": ["KTCS Services (케이티씨에스서비스)", "Hwasung Valve (화성밸브공업)",
           "Kumbi Glass (금비유리)", "Innodep Vision (이노뎁비전)",
           "WCP Separator (더블유씨피분리막)"],
    "S7": ["Chemtronics Materials (켐트로닉스소재)", "Konan Software (코난소프트)",
           "Hanwool Materials (한울소재)", "Jokwang ILI Valve (조광밸브)",
           "Hwaseung Enterprise (화승엔터)"],
}


def _profiles() -> dict[str, dict]:
    return {c["corp_code"]: c for c in json.loads(PROFILES.read_text())["companies"]}


def _years(company: dict, count: int) -> list[dict]:
    """The real statements, newest first, cut to `count` fiscal years.

    `fiscal_year_of_report` is 2025, so 당기/전기/전전기 are FY2025/2024/2023.
    """
    acc = company["major_accounts"]
    rows = []
    for slot, fy in (("current", 2025), ("prior", 2024), ("prior_2", 2023)):
        rows.append({
            "fy": fy,
            "revenue": company["revenue"][slot],
            "total_liabilities": acc["부채총계"][slot],
            "total_equity": acc["자본총계"][slot],
            "operating_income": acc["영업이익"][slot],
        })
    return rows[:count]


def _interest(row: dict, coverage: float | None) -> int:
    """Interest expense (이자비용), solved back from the target coverage ratio.

    A loss-making company has no positive operating income to divide, so
    `coverage=None` prices the debt instead — 4.5% of liabilities (부채총계),
    which is the only other figure on the file that bears any relation to it.
    Writing a coverage target for a company at a loss would be a number with no
    meaning: V-22 would report it negative whatever we chose.
    """
    op = row["operating_income"]
    if coverage is not None and op is not None and op > 0:
        return int(round(op / coverage, -6))
    liab = row["total_liabilities"] or 0
    return int(round(liab * 0.045, -6)) or 1_000_000


def build(key: tuple[str, int], cell: dict, company: dict) -> CaseInput:
    """One cell as a filled form. Nothing random: every figure is the cell's."""
    track, level = key
    amount = cell["amount"]
    count = cell.get("years", 3)
    rows = _years(company, count)

    for row in rows:
        row["interest_expense"] = _interest(row, cell.get("coverage"))

    # The VAT tax base (과세표준) is solved from the target gap, not entered
    # directly: V-24 divides by the declared figure, so fixing the gap and
    # deriving the operand keeps the intent legible. Gaps are unsigned, so
    # declaring short of the audited revenue is the case we construct.
    vat = []
    for row, gap in zip(rows, cell["vat_gap"]):
        if row["revenue"] is None:
            continue
        vat.append({"fy": row["fy"], "revenue": int(round(row["revenue"] / (1 + gap / 100)))})

    est = date.fromisoformat(company["established_date"])
    real_age = round((date.fromisoformat(AS_OF) - est).days / 365.25, 1)

    exist = int(round(amount * cell["exist"], -6))
    group = int(round(amount * cell["grp"], -6)) or None
    single_cap, group_cap = cell["caps"]

    form = {
        "corp_name": NAMES[track][level],
        "corp_code": None,
        "as_of": AS_OF,
        "application": {
            "amount": amount,
            "purpose": cell.get("purpose", "Working Capital Revolving"),
            "tenor_months": cell.get("tenor", 12),
            "loan_type": cell.get(
                "loan_type", "guarantee" if "guarantee" in cell else "collateral"
            ),
            "request_type": "rollover" if track == "S1" else "new",
        },
        "cb": {
            "corp_grade": cell["grade"],
            "corp_delinquency": {
                "is_delinquent": False, "max_overdue_days": 0, "overdue_amount": 0
            },
            "ceo_grade": cell["ceo_grade"],
            "ceo_delinquency": dict(
                zip(
                    ("is_delinquent", "max_overdue_days", "overdue_amount"),
                    cell.get("ceo_overdue", (False, 0, 0)),
                )
            ),
        },
        "tax": {
            "arrears_flag": bool(cell.get("arrears")),
            "arrears_amount": cell.get("arrears", 0),
            "as_of": AS_OF,
        },
        "no_filing": {
            # A fabricated registration number (사업자등록번호): the real one is
            # the registrant's identity, and this case is not that registrant.
            "reg_number": f"{700 + level}-86-{int(company['corp_code']) % 100000:05d}",
            "industry_code": company["industry_code"],
            "business_purpose": cell["text"],
            "years_in_business": cell.get("age", real_age),
            "existing_total": exist,
            "statements": rows,
        },
        "guarantee_letter": None,
        "appraisals": [],
        "recognition_ratios": [],
        "vat_revenue": vat,
        "group_total": group,
        "caps": {
            "single_borrower": int(round(amount * single_cap, -6)),
            "group": int(round(amount * group_cap, -6)),
        },
    }

    if "guarantee" in cell:
        share, verified = cell["guarantee"]
        form["guarantee_letter"] = {
            "issuer": "신용보증기금" if verified else "기술보증기금",
            "kind": "대출보증",
            "letter_id": f"G-2026-{track}{level}",
            "amount": int(round(amount * share, -6)),
            "coverage_ratio": share,
            "verified": verified,
        }

    if "cover" in cell:
        appraised = int(round(amount * cell["cover"] / cell["ratio"], -6))
        form["appraisals"] = [{
            "kind": "부동산",
            "value": appraised,
            "senior_liens": int(round(appraised * cell["liens"], -6)),
        }]
        form["recognition_ratios"] = [{"kind": "부동산", "ratio": cell["ratio"]}]

    return CaseInput.model_validate(form)


def assess(form: CaseInput) -> dict:
    """Run the free half of the pipeline: L1, L2, L4, the flags and the queue.

    The industry (업종) screen and the judge are both skipped on purpose — they
    bill, and neither feeds `check_policy` or `route`. What comes back is what
    the deterministic rules make of the case.
    """
    case = from_no_filing(form, form.as_of)
    fin = derive_fin(case)
    collateral, limit = derive_risk(case)
    derived = Derived(fin=fin, collateral=collateral, limit=limit)

    flags = check_policy(case, derived)
    confidences = [
        processing_confidence(case, fin),
        risk_confidence(collateral, limit),
    ]
    queue, reasons = route(
        case, derived, confidences=[c.confidence for c in confidences]
    )

    abstained = sorted(
        f"{layer}.{name}"
        for layer, sub in (("fin", fin), ("collateral", collateral), ("limit", limit))
        for name, member in sub
        if member.value is None
    )
    return {
        "flags": [f.name for f in flags],
        "flag_detail": {f.name: f.detail for f in flags},
        "queue": queue,
        "routing_reason": reasons,
        "abstained": abstained,
        "confidence": {c.agent: c.confidence for c in confidences},
    }


def main(write: bool = True) -> int:
    profiles = _profiles()
    manifest = {
        "meta": {
            "version": "0.3",
            "date": AS_OF,
            "purpose": "Six scenario tracks x five levels over 30 DART-sourced "
                       "financial profiles. Extends sample_cases_v0_2_scenarios.json.",
            "real": "statements only — revenue (매출액), liabilities (부채총계), "
                    "equity (자본총계) and operating income (영업이익), from "
                    "dart_profiles.json (FY2025/2024/2023, OFS).",
            "fabricated": "identity, bureau grade (기업신용등급), delinquency "
                          "(연체), tax arrears (체납), VAT tax base (과세표준), "
                          "appraisal (감정평가액), recognition ratio (담보인정비율), "
                          "lending caps (여신한도), exposure, interest expense "
                          "(이자비용) and the request itself.",
            "not_attributable": "No credit attribute here describes the DART "
                                "registrant named by dart_corp_code. The company "
                                "identity is fabricated for exactly that reason.",
            "labelling": "Intention-labelled, not expert-labelled. `intent` is "
                         "what the construction meant to fire; `flags` is what "
                         "check_policy actually fired. Neither is an "
                         "approve/conditional/decline ground truth.",
            "limits": [
                "Amounts are chosen to exercise the authority ladder (branch_max "
                "5bn, hq_max 20bn), so request-to-revenue is unrealistically low "
                "for the large band. Resolving TBD-E20 changes the whole column.",
                "Business age (업력) is fabricated on every S3 case: the youngest "
                "registrant in the source set is 9.3 years old and the startup "
                "track needs under 3.",
                "R-53 currently fires on every case — V-30's extraction factor "
                "predates the form-only path — so the queue column is dominated "
                "by it until the factor set is recalibrated.",
            ],
            "tracks": TRACKS,
            "levels": LEVELS,
        },
        "cases": {},
    }

    mismatches = []
    for (track, level), cell in CELLS.items():
        company = profiles[cell["corp"]]
        case_id = f"C-2026-{track}-L{level}"
        form = build((track, level), cell, company)
        result = assess(form)

        structural = set(TRACKS[track]["structural"])
        if "AMOUNT_ABOVE_HQ_AUTHORITY" in cell["intent"]:
            # The authority ladder names only the top rung crossed
            # (hq_authority_suppresses_branch), so the track's own flag is
            # replaced here, not joined.
            structural.discard("AMOUNT_ABOVE_BRANCH_AUTHORITY")
        intent = sorted(set(cell["intent"]) | structural)
        fired = sorted(result["flags"])
        if intent != fired:
            mismatches.append((case_id, sorted(set(intent) - set(fired)),
                               sorted(set(fired) - set(intent))))

        manifest["cases"][case_id] = {
            "track": track,
            "level": level,
            "level_means": LEVELS[level],
            "scenario_text": cell["text"],
            "company_name": form.corp_name,
            "dart_corp_code": cell["corp"],
            "dart_size_band": company["size_band"],
            "industry_code": company["industry_code"],
            "years_in_business": form.no_filing.years_in_business,
            "years_in_business_fabricated": "age" in cell,
            "amount": cell["amount"],
            "loan_type": form.application.loan_type,
            "statement_years": [r["fy"] for r in _years(company, cell.get("years", 3))],
            "intent": intent,
            "flags": fired,
            "flag_detail": result["flag_detail"],
            "queue": result["queue"],
            "routing_reason": result["routing_reason"],
            "abstained": result["abstained"],
            "confidence": result["confidence"],
        }

        if write:
            folder = RAW_DIR / case_id
            folder.mkdir(exist_ok=True)
            (folder / "case_input.json").write_text(
                form.model_dump_json(indent=2, exclude_none=False) + "\n",
                encoding="utf-8",
            )

    if write:
        MANIFEST.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    print(f"{len(CELLS)} cases{'  written to ' + str(RAW_DIR) if write else '  (check only)'}")
    print(f"{'case':16} {'queue':16} flags")
    for case_id, row in manifest["cases"].items():
        print(f"{case_id:16} {row['queue']:16} {', '.join(row['flags']) or '—'}")

    if mismatches:
        print(f"\n{len(mismatches)} cell(s) where intent and outcome disagree:")
        for case_id, missing, extra in mismatches:
            print(f"  {case_id}: intended-not-fired {missing or '—'} "
                  f"| fired-not-intended {extra or '—'}")
    else:
        print("\nevery cell fired exactly the flags it intended")
    return len(mismatches)


if __name__ == "__main__":
    sys.exit(0 if main(write="--check" not in sys.argv) == 0 else 1)
