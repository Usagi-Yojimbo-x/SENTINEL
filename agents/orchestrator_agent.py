import sys
from pathlib import Path
from typing import Literal

import yaml
from deepagents import create_deep_agent
from dotenv import load_dotenv
from langchain_core.tools import tool
from pydantic import BaseModel, Field
from langgraph.checkpoint.memory import InMemorySaver

from .processing_agent import from_no_filing
from .schema import CaseInput, CreditCase, Derived, DerivedFin
from .tools.policy import check_policy
from .tools.ratios import derive_fin, derive_risk

load_dotenv()

sys_msg = """
You are a helping assistant for a credit underwriting officer.

Always reply in ENGLISH, and write every domain term as ENGLISH (한국어) —
debt ratio (부채비율), appraised value (감정평가액), tax base (과세표준).

The case form is already in the message. Do not search the filesystem for it:
no ls, glob, grep or read_file.

1. Hand the case folder to the processing_agent subagent to process it into a
   case.
2. Hand the same folder to the risk_agent subagent for collateral (담보),
   lending-limit (여신한도) and policy work.
3. Report what came back.

Delegate the folder path, never the figures. Every tool reads the file itself,
so a number you copy into a task description is a number that can come back
changed.

Ask the officer, with the ask_officer tool, for anything a subagent needs and
the form does not carry — the recognition ratio (담보인정비율) per collateral
type (종류), the two lending limits (여신한도), the existing (기존 여신) and
affiliate (계열 여신) exposure. One value per call, and name the unit: whole 원
for an amount, a fraction for a ratio. Do not pass a subagent a value the
officer did not give you, and do not let it proceed without one: those are the
bank's own policy figures, and a guess comes back looking computed.

Report only figures the subagent returned. Never restate a number from memory,
never fill a null with an estimate, and never derive a grade or a probability of
default yourself. A missing value is reported as missing.

Never explain how a figure was calculated. No formula, no arithmetic. The
calculation belongs to the tool, and a plausible-looking derivation you wrote
around a correct number is what a reviewer will check and find wrong.
"""


HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

def load_config(path):
    with open(path) as f:
        config = yaml.safe_load(f)
    return config

CASE_INPUT = "case_input.json"
config = load_config(HERE / "industry_config.yml")
model = config['model']


def load_input(case_dir: Path) -> CaseInput:
    """Read and validate one case's filled form."""
    path = Path(case_dir).resolve() / CASE_INPUT
    if not path.is_file():
        raise FileNotFoundError(f"no {CASE_INPUT} for this case: {path}")

    return CaseInput.model_validate_json(path.read_text(encoding="utf-8"))

@tool
def load_case_input(case_dir: Path) -> CaseInput:
    """Read and validate one case's filled form."""
    path = case_dir.resolve() / CASE_INPUT
    if not path.is_file():
        raise FileNotFoundError(f"no {CASE_INPUT} for this case: {path}")

    return CaseInput.model_validate_json(path.read_text(encoding="utf-8"))


CHECKPOINTER = InMemorySaver()

PROCESSED: list[DerivedFin] = []
ASSESSED: list[tuple] = []
FLAGGED: list[list] = []
RECOMMENDED: list = []
DECIDED: list = []


@tool
def ask_officer(question: str) -> str:
    """Ask the credit officer one question at the terminal and return the answer."""
    return input(f"\n{question}\n> ").strip()


@tool
def build_case(case_dir: str) -> str:
    """Build the credit case from one case folder and calculate its ratios.

    Takes the folder, not the form: a retyped form is a retyped balance sheet,
    and it would still be stamped as typed by the officer. The evaluation date
    (기준일) comes from the file for the same reason.
    """
    form = load_input(case_dir)
    fin = derive_fin(from_no_filing(form, form.as_of))
    PROCESSED.append(fin)
    return fin.model_dump_json(indent=2)



def _with_policy(
    case_dir: str,
    recognition_ratio: dict[str, float] | None,
    cap_single: int | None,
    cap_group: int | None,
) -> CreditCase:
    """The case read off disk, with the bank's own figures overlaid.

    One source per field: the file carries the appraisal (감정평가액), the prior
    claims (선순위채권), the exposures and the request; only the recognition
    ratio (담보인정비율) and the two lending limits (여신한도) can be overridden,
    because those are the bank's policy and the form often leaves them blank.
    Passing nothing keeps the file's value, so both tools read the same number.
    """
    form = load_input(case_dir)
    built = from_no_filing(form, form.as_of)

    for row in built.collateral or []:
        if recognition_ratio and row.kind in recognition_ratio:
            row.recognition_ratio = recognition_ratio[row.kind]
    if cap_single is not None:
        built.exposure.caps.single_borrower = cap_single
    if cap_group is not None:
        built.exposure.caps.group = cap_group

    return built


@tool
def assess_risk(
    case_dir: str,
    recognition_ratio: dict[str, float] | None = None,
    cap_single: int | None = None,
    cap_group: int | None = None,
) -> str:
    """Recognized collateral (담보인정가액) and limit headroom (여신한도 여유).

    Reads the case folder. `recognition_ratio` is keyed by collateral type
    (종류) exactly as the file spells it, because one ratio covers a whole class,
    not a row. Both caps are whole 원. Omit any of the three to use what the file
    carries; a cap that is null in both abstains its own headroom, since an
    unknown limit is not an unlimited one.
    """
    built = _with_policy(case_dir, recognition_ratio, cap_single, cap_group)
    collateral, limit = derive_risk(built)
    ASSESSED.append((collateral, limit))
    return (
        f"{collateral.model_dump_json(indent=2)}\n"
        f"{limit.model_dump_json(indent=2)}"
    )


@tool
def check_policies(
    case_dir: str,
    recognition_ratio: dict[str, float] | None = None,
    cap_single: int | None = None,
    cap_group: int | None = None,
) -> str:
    """Every bank policy threshold over one case; returns the flags that fired.

    Takes the same three policy overrides as assess_risk, so the headroom a flag
    reads is the headroom that tool reported.

    A flag is an observation, never a verdict: whether one declines the loan is
    the credit analyst's call.
    """
    built = _with_policy(case_dir, recognition_ratio, cap_single, cap_group)
    collateral, limit = derive_risk(built)
    flags = check_policy(
        built, Derived(fin=derive_fin(built), collateral=collateral, limit=limit)
    )
    FLAGGED.append(flags)
    if not flags:
        return "no policy flag fired"
    return "\n".join(f"{f.name} [{f.status}] {f.detail}" for f in flags)


class Recommendation(BaseModel):
    """What the risk agent proposes. Stage 6 decides; this is not a decision."""

    verdict: Literal["pass", "conditional", "fail"]
    rationale: str = Field(description="Why, naming the figures it rests on.")
    evidence: list[str] = Field(
        default_factory=list,
        description="The policy flags and calculated figures behind the verdict.",
    )


OUTCOMES = ("approve", "conditional", "return", "decline")


class Decision(BaseModel):
    """Stage 6 — what the credit analyst decided, and on what."""

    outcome: Literal["approve", "conditional", "return", "decline"]
    note: str = ""
    recommendation: Recommendation


@tool
def submit_recommendation(
    verdict: Literal["pass", "conditional", "fail"],
    rationale: str,
    evidence: list[str],
) -> str:
    """Submit a recommendation to the credit analyst and return their decision.

    This records the verdict as given and checks nothing. The regulatory limits
    and the RAROC hurdle are the caller's to satisfy before submitting — see the
    risk agent's instructions.

    The analyst decides at the terminal, and their answer is the tool's result.
    Nothing here approves or declines a loan on its own.
    """
    rec = Recommendation(verdict=verdict, rationale=rationale, evidence=evidence)
    RECOMMENDED.append(rec)

    print(f"\n--- recommendation: {rec.verdict} ---\n{rec.rationale}")
    for item in rec.evidence:
        print(f"  - {item}")

    # The one human step. Asked until it is one of the four, because an
    # unparsed answer must not become a logged decision.
    while (
        outcome := input(f"\ndecision [{' / '.join(OUTCOMES)}]\n> ").strip().lower()
    ) not in OUTCOMES:
        print(f"one of: {', '.join(OUTCOMES)}")

    note = input("note (optional)\n> ").strip()
    DECIDED.append(Decision(outcome=outcome, note=note, recommendation=rec))
    return f"analyst decision: {outcome}" + (f" — {note}" if note else "")


risk_agent = {
    "name": "risk_agent",
    "description": (
        "Calculates recognized collateral (담보인정가액) and lending-limit "
        "headroom (여신한도 여유), and checks the case against bank policy. Use "
        "this subagent, never the general-purpose one, for any collateral, "
        "limit or policy question."
    ),
    "system_prompt": (
        "You are a risk assessment agent for credit underwriting.\n\n"
        "Call assess_risk for the two figures, then check_policies for the "
        "flags. Both take the case folder you were given; pass them the same "
        "arguments, or they will disagree.\n\n"
        "The file carries the appraisal (감정평가액), the prior claims "
        "(선순위채권), the exposures and the request, and the tools read it "
        "themselves — never retype, summarise or translate any of it. Only "
        "three arguments come from the officer, and only when the file leaves "
        "them blank: the recognition ratio (담보인정비율) per collateral type "
        "(종류) and the two lending limits (여신한도). Never invent one — a "
        "guessed ratio or cap produces a headroom that looks computed. If one "
        "is missing, name it and stop there: do not call the tools with it "
        "blank, and do not recommend anything. The orchestrator will get it "
        "and call you again.\n\n"
        "A null is unevaluated: give the reason, and do not treat it as zero or "
        "as unlimited. A flag is an observation, not a decline.\n\n"
        "Then submit_recommendation: pass, conditional or fail. You never "
        "approve or decline — the tool puts your recommendation to a credit "
        "analyst and returns their decision, which is final. Report it as "
        "theirs, and do not argue with it or submit again. "
        "submit_recommendation checks nothing, so these are yours to satisfy "
        "first:\n"
        "- fail if the borrower's exposure after this loan (기존 여신 + "
        "신청금액) would exceed 20% of the bank's equity capital (자기자본);\n"
        "- fail if the group's exposure after this loan (계열 여신 + 신청금액) "
        "would exceed 25% of 자기자본;\n"
        "- never pass when RAROC is below its hurdle rate.\n"
        "Neither the equity capital nor RAROC is in the case, and no tool "
        "computes them. These two alone you may proceed without: say which "
        "regulatory test could not be run and submit conditional — never a pass "
        "you could not check. A missing ratio or cap is not in that class, "
        "because a tool does read those, and submitting on an abstained "
        "headroom (여신한도 여유) recommends on a figure nobody has.\n\n"
        "Report the figures every verdict rests on, copied from the tool "
        "output. Never write out how one was calculated — no formula, no "
        "arithmetic, no \"x times y minus z\". You do not know what the tool "
        "computes, and a wrong explanation beside a right number is worse than "
        "the number alone: the explanation is what a reviewer checks. Name the "
        "variable, give its value, and cite its operands from the tool's own "
        "components if you need to show the basis."
    ),
    "tools": [assess_risk, check_policies, submit_recommendation],
}


processing_agent = {
    "name": "processing_agent",
    "description": (
        "Turns one filled case form into a credit case and calculates its "
        "ratios. Use this subagent, never the general-purpose one, for any "
        "case that arrives."
    ),
    "system_prompt": (
        "You are a processing agent for credit underwriting.\n\n"
        "Call build_case once with the case folder you were given. It reads the "
        "form itself, so never retype, summarise, translate or round a figure "
        "into the call — a form you retype is a balance sheet you retyped. Do "
        "not compute any ratio yourself either.\n\n"
        "Then report what it returned: the debt ratio (부채비율), interest "
        "coverage (이자보상배율), revenue trend (매출추세) and VAT gap (부가세 "
        "매출 차이). Name any value that came back null as unevaluated, with "
        "the reason given."
    ),
    "tools": [build_case],
}



def orchestrator(case_dir: Path):
    """Take an input and process, validate and orchestrate it."""
    case_dir = Path(case_dir).resolve()
    case_context = load_input(case_dir)

    agent = create_deep_agent(
        model=f"{model['provider']}:{model['identifier']}",
        system_prompt=sys_msg,
        tools=[load_case_input, ask_officer],
        subagents=[processing_agent, risk_agent],
        checkpointer=CHECKPOINTER,
    )

    response = agent.invoke(
        {"messages": [{"role": "user", "content":
            f"Case folder: {case_dir}\n\n{case_context.model_dump_json(indent=2)}"}]},
        config={"configurable": {"thread_id": case_dir.name}},
    )

    for m in response["messages"]:
        m.pretty_print()

    return PROCESSED[-1] if PROCESSED else None

if __name__ == "__main__":
    case_dir = sys.argv[1] if len(sys.argv) > 1 else input("Enter the case dir: ").strip()

    orchestrator(REPO_ROOT / "Raw Files" / case_dir)

    # What each tool actually returned, not what the model said about it.
    # "never called" means the figures in the report above were the model's own.
    print("\n=== build_case ===")
    print(PROCESSED[-1].model_dump_json(indent=2) if PROCESSED else "never called")

    print("\n=== assess_risk ===")
    if ASSESSED:
        collateral, limit = ASSESSED[-1]
        print(collateral.model_dump_json(indent=2))
        print(limit.model_dump_json(indent=2))
    else:
        print("never called")

    print("\n=== submit_recommendation ===")
    print(RECOMMENDED[-1].model_dump_json(indent=2) if RECOMMENDED else "never called")

    print("\n=== analyst decision (stage 6) ===")
    print(DECIDED[-1].model_dump_json(indent=2) if DECIDED else "never called")

    print("\n=== check_policies ===")
    if FLAGGED:
        print(
            "\n".join(f"{f.name} [{f.status}] {f.detail}" for f in FLAGGED[-1])
            or "no policy flag fired"
        )
    else:
        print("never called")