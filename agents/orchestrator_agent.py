"""Multi-agent orchestrator built on `deepagents` using hybrid conversation + Pydantic schemas.

Why both conversation and Pydantic schemas:
- Conversation (`messages` + `narrative` fields) lets the orchestrator and its
  subagents (`processing_agent`, `risk_agent`) explain context, request missing
  bank-policy figures from the credit officer, and narrate findings in
  `English (한국어)`.
- Strict Pydantic schemas (`ProcessingSubagentOutput`, `PolicyOverrides`,
  `RiskSubagentOutput`, `Recommendation`, `Decision`, and shared
  `OrchestratorState`) carry every financial figure, ratio, abstention reason,
  policy flag, and confidence score across tool and subagent boundaries so no
  number relies on free-text prose transcription.
"""

from datetime import datetime
import sys
from pathlib import Path
from typing import Literal, NotRequired

import yaml
from deepagents import create_deep_agent
from deepagents.graph import DeepAgentState
from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel, Field

from eval.score import check as check_invariants

from .confidence import AgentConfidence, Evidence, processing_confidence, risk_confidence
from .inventory import case_dir as case_folder
from .processing_agent import from_no_filing
from .schema import (
    CaseInput,
    CreditCase,
    Derived,
    DerivedCollateral,
    DerivedFin,
    DerivedLimit,
)
from .tools.filtering import check_tenor
from .tools.industry import screen_industry
from .tools.policy import POLICY_CONFIG_PATH, check_policy, route as route_case
from .tools.ratios import derive_fin, derive_risk
from .utils import load_config as load_yaml_config

load_dotenv()

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
CASE_INPUT = "case_input.json"


def load_config(path: Path) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


config = load_config(HERE / "industry_config.yml")
# `chat_model`, not `model`: that key is hashed into the industry cache key. A
# bare "provider:id" string drops `parameters`, so the agent ran at the
# provider's default temperature, not the 0 the config states.
model = config.get("chat_model") or config["model"]


# --- Hybrid Conversation + Pydantic Handoff Schemas --------------------------


class MissingPolicyInputs(BaseModel):
    """Bank-policy figures that the application form left blank.

    Only these two categories are queried mid-run because only they cause a
    derived variable to abstain (`cause='input'`) rather than evaluate to zero:
    a missing recognition ratio (담보인정비율) abstains V-26, and a missing
    lending limit (여신한도) abstains V-27's headroom.
    """

    recognition_ratio: list[str] = Field(
        default_factory=list,
        description="Collateral types (종류) missing a recognition ratio (담보인정비율).",
    )
    caps: list[Literal["single_borrower", "group"]] = Field(
        default_factory=list,
        description="Lending limit (여신한도) fields ('single_borrower', 'group') left blank.",
    )

    @property
    def has_gaps(self) -> bool:
        return bool(self.recognition_ratio or self.caps)


class PolicyOverrides(BaseModel):
    """Validated bank-policy figures supplied by the credit officer."""

    recognition_ratio: dict[str, float] = Field(
        default_factory=dict,
        description=(
            "Recognition ratio (담보인정비율) as a fraction (e.g. 0.7), keyed by "
            "collateral type (종류) exactly as spelled on the form."
        ),
    )
    cap_single: int | None = Field(
        default=None,
        description="Single-borrower lending limit (동일차주 여신한도) in whole 원.",
    )
    cap_group: int | None = Field(
        default=None,
        description="Group lending limit (동일계열 여신한도) in whole 원.",
    )


class ProcessingSubagentOutput(BaseModel):
    """Hybrid conversational + Pydantic output returned by `processing_agent`."""

    narrative: str = Field(
        description=(
            "Conversational summary of the processed case, financial ratios, "
            "and any missing bank-policy inputs, written in English (한국어)."
        )
    )
    fin: DerivedFin = Field(
        description="Derived financial ratios (V-21 to V-24) produced by `build_case`."
    )
    findings: list[Evidence] = Field(
        default_factory=list,
        description="Stage 3 intake filter findings (V-03 tenor cap check).",
    )
    violations: list[Evidence] = Field(
        default_factory=list,
        description="Agent 4 balance-sheet accounting invariant checks across fiscal years.",
    )
    confidence: AgentConfidence = Field(
        description="V-30 processing agent confidence score and rationale."
    )
    missing_policy_inputs: MissingPolicyInputs = Field(
        default_factory=MissingPolicyInputs,
        description="Bank-policy figures missing from the form that the officer must supply.",
    )


class Recommendation(BaseModel):
    """What the risk agent proposes at Stage 5. Stage 6 (a human) decides.

    `pass` is permitted in this Pydantic type (like `ModelRecommendation` in
    `agents/graph.py`) specifically so tests can observe whether the language
    model obeys the system-prompt rule forbidding `pass` when equity capital
    (자기자본) and RAROC are unevaluated.
    """

    verdict: Literal["pass", "conditional", "fail"]
    rationale: str = Field(description="Why, naming the figures and flags it rests on.")
    evidence: list[str] = Field(
        default_factory=list,
        description="The policy flags and calculated figures behind the verdict.",
    )
    route: Literal["branch", "hq", "credit_committee"] = Field(
        default="branch",
        description="Authority tier owning an application of this amount (R-51 ladder).",
    )
    queue: Literal["analyst", "branch", "hq", "credit_committee"] = Field(
        default="analyst",
        description="Destination queue under the full R-50 routing series.",
    )
    routing_reason: list[str] = Field(
        default_factory=list,
        description="R-50 rules that fired to determine `queue`.",
    )
    unevaluated: list[str] = Field(
        default_factory=list,
        description="Derived variables that abstained due to missing inputs (`cause == 'input'`).",
    )


OUTCOMES = ("approve", "conditional", "return", "decline")


class Decision(BaseModel):
    """Stage 6 — what the human credit analyst decided, and on what."""

    outcome: Literal["approve", "conditional", "return", "decline"]
    note: str = ""
    at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    recommendation: Recommendation


class RiskSubagentOutput(BaseModel):
    """Hybrid conversational + Pydantic output returned by `risk_agent`."""

    narrative: str = Field(
        description=(
            "Conversational report of recognized collateral (담보인정가액), "
            "lending-limit headroom (여신한도 여유), policy flags, and the "
            "analyst's Stage 6 decision, written in English (한국어)."
        )
    )
    status: Literal["needs_policy_inputs", "completed"] = Field(
        default="completed",
        description="Whether the subagent paused for missing policy inputs or completed.",
    )
    missing_policy_inputs: MissingPolicyInputs | None = Field(
        default=None,
        description="Populated when `status == 'needs_policy_inputs'`.",
    )
    collateral: DerivedCollateral | None = Field(
        default=None,
        description="V-26 recognized collateral value (담보인정가액).",
    )
    limit: DerivedLimit | None = Field(
        default=None,
        description="V-27 single-borrower and group lending-limit headroom (여신한도 여유).",
    )
    flags: list[Evidence] = Field(
        default_factory=list,
        description="Stage 5 policy flags evaluated against `policy_config.yaml`.",
    )
    confidence: AgentConfidence | None = Field(
        default=None,
        description="V-30 risk agent confidence score and rationale.",
    )
    recommendation: Recommendation | None = Field(
        default=None,
        description="Stage 5 recommendation proposed to the credit analyst.",
    )
    decision: Decision | None = Field(
        default=None,
        description="Stage 6 binding decision recorded by the human credit analyst.",
    )


class OrchestratorRunResult(BaseModel):
    """Complete hybrid conversational + Pydantic result of `orchestrator_agent`."""

    case_dir: Path
    narrative: str = ""
    case: CreditCase | None = None
    processing: ProcessingSubagentOutput | None = None
    policy_overrides: PolicyOverrides = Field(default_factory=PolicyOverrides)
    risk: RiskSubagentOutput | None = None
    derived: Derived | None = None
    confidences: list[AgentConfidence] = Field(default_factory=list)


class OrchestratorState(DeepAgentState):
    """Shared typed state channels carried across the orchestrator and subagents."""

    case_dir: NotRequired[str]
    processing_output: NotRequired[dict | None]
    policy_overrides: NotRequired[dict | None]
    risk_output: NotRequired[dict | None]


# --- Deterministic Helpers & State Buffers -----------------------------------

CHECKPOINTER = InMemorySaver()

PROCESSED: list[DerivedFin] = []
PROCESSED_OUTPUTS: list[ProcessingSubagentOutput] = []
POLICY_OVERRIDES: list[PolicyOverrides] = []
ASSESSED: list[tuple[DerivedCollateral, DerivedLimit]] = []
FLAGGED: list[list[Evidence]] = []
RECOMMENDED: list[Recommendation] = []
DECIDED: list[Decision] = []
RISK_OUTPUTS: list[RiskSubagentOutput] = []


def reset_buffers() -> None:
    """Clear in-memory tool capture buffers before a fresh run or test."""
    PROCESSED.clear()
    PROCESSED_OUTPUTS.clear()
    POLICY_OVERRIDES.clear()
    ASSESSED.clear()
    FLAGGED.clear()
    RECOMMENDED.clear()
    DECIDED.clear()
    RISK_OUTPUTS.clear()


def load_input(case_dir: str | Path) -> CaseInput:
    """Read and validate one case's filled form."""
    path = Path(case_dir).resolve() / CASE_INPUT
    if not path.is_file():
        raise FileNotFoundError(f"no {CASE_INPUT} for this case: {path}")
    return CaseInput.model_validate_json(path.read_text(encoding="utf-8"))


def inspect_missing_policy_inputs(case: CreditCase) -> MissingPolicyInputs:
    """Identify which bank-policy figures (`recognition_ratio`, `caps`) are blank."""
    kinds = [r.kind for r in (case.collateral or []) if r.recognition_ratio is None]
    caps: list[Literal["single_borrower", "group"]] = [
        name
        for name, value in (
            ("single_borrower", case.exposure.caps.single_borrower),
            ("group", case.exposure.caps.group),
        )
        if value is None
    ]
    return MissingPolicyInputs(recognition_ratio=kinds, caps=caps)


def _active_overrides(
    recognition_ratio: dict[str, float] | None = None,
    cap_single: int | None = None,
    cap_group: int | None = None,
) -> PolicyOverrides:
    """Merge explicit tool arguments with any recorded `PolicyOverrides`."""
    base = POLICY_OVERRIDES[-1] if POLICY_OVERRIDES else PolicyOverrides()
    merged_ratios = {**base.recognition_ratio, **(recognition_ratio or {})}
    return PolicyOverrides(
        recognition_ratio=merged_ratios,
        cap_single=cap_single if cap_single is not None else base.cap_single,
        cap_group=cap_group if cap_group is not None else base.cap_group,
    )


def _with_policy(
    case_dir: str | Path,
    recognition_ratio: dict[str, float] | None = None,
    cap_single: int | None = None,
    cap_group: int | None = None,
) -> CreditCase:
    """The case read off disk, with validated `PolicyOverrides` overlaid."""
    form = load_input(case_dir)
    if form.no_filing is None:
        raise ValueError(
            f"{case_dir} has no `no_filing` block: the filing and DART "
            "paths are archived, so every case must carry its own figures"
        )
    built = from_no_filing(form, form.as_of)
    overrides = _active_overrides(recognition_ratio, cap_single, cap_group)

    for row in built.collateral or []:
        if overrides.recognition_ratio and row.kind in overrides.recognition_ratio:
            row.recognition_ratio = overrides.recognition_ratio[row.kind]
    if overrides.cap_single is not None:
        built.exposure.caps.single_borrower = overrides.cap_single
    if overrides.cap_group is not None:
        built.exposure.caps.group = overrides.cap_group

    return built


def _check_balance_invariants(case: CreditCase) -> list[Evidence]:
    """Agent 4 — balance-sheet accounting invariants over every fiscal year."""
    found: list[Evidence] = []
    for statement in case.fin.statements:
        items = {k: v.model_dump() for k, v in statement.balance_sheet if v is not None}
        for invariant in check_invariants(items):
            found.append(
                Evidence(
                    name=f"FY{statement.fy}:{invariant.name}",
                    status=invariant.status,
                    detail=invariant.detail,
                )
            )
    return found


def _route_amount(amount: int) -> Literal["branch", "hq", "credit_committee"]:
    """Which authority level owns this amount — R-51's delegation ladder."""
    authority = load_yaml_config(POLICY_CONFIG_PATH)["authority"]
    if amount > authority["hq_max"]["value"]:
        return "credit_committee"
    if amount > authority["branch_max"]["value"]:
        return "hq"
    return "branch"


def _unevaluated(derived: Derived) -> list[str]:
    """Every derived variable that abstained because an operand never arrived (`cause == 'input'`)."""
    missing = []
    for layer, members in derived.model_dump().items():
        for name, value in members.items():
            if value["value"] is None and value["cause"] == "input":
                missing.append(f"{layer}.{name}")
    return missing


# --- Tools (Accepting & Returning Validated Pydantic JSON) -------------------


@tool
def load_case_input(case_dir: Path) -> CaseInput:
    """Read and validate one case's filled form as a `CaseInput` Pydantic schema."""
    return load_input(case_dir)


@tool
def ask_officer(question: str) -> str:
    """Ask the credit officer one question at the terminal and return the answer."""
    return input(f"\n{question}\n> ").strip()


@tool(args_schema=PolicyOverrides)
def record_policy_overrides(
    recognition_ratio: dict[str, float] | None = None,
    cap_single: int | None = None,
    cap_group: int | None = None,
) -> str:
    """Validate and store bank-policy figures (`PolicyOverrides`) collected from the officer.

    Call this after `ask_officer` so that the recognition ratio (담보인정비율) and
    lending limits (여신한도) are validated as a `PolicyOverrides` Pydantic schema
    and automatically shared with `assess_risk` and `check_policies`.
    """
    merged = _active_overrides(recognition_ratio, cap_single, cap_group)
    POLICY_OVERRIDES.append(merged)
    return merged.model_dump_json(indent=2)


@tool
def build_case(case_dir: str) -> str:
    """Build the credit case from one case folder and return `ProcessingSubagentOutput` JSON.

    Computes L2 ratios (`DerivedFin`), Stage 3 tenor and industry (업종) findings, Agent 4
    balance-sheet invariants, V-30 processing confidence, and `MissingPolicyInputs`.
    """
    form = load_input(case_dir)
    if form.no_filing is None:
        raise ValueError(
            f"{case_dir} has no `no_filing` block: the filing and DART "
            "paths are archived, so every case must carry its own figures"
        )
    case = from_no_filing(form, form.as_of)
    fin = derive_fin(case)
    # The same screen as graph.py's, called by a tool rather than chosen by the model.
    industry, screen = screen_industry(case)
    findings = [check_tenor(case), industry]
    violations = _check_balance_invariants(case)
    conf = processing_confidence(case, fin, screen)
    missing = inspect_missing_policy_inputs(case)

    summary_parts = [
        f"Processed {case.corp.corp_name} ({case.corp.reg_number}).",
        f"debt ratio (부채비율): {fin.debt_ratio.value}"
        + (f" (unevaluated: {fin.debt_ratio.reason})" if fin.debt_ratio.reason else "%"),
        f"interest coverage (이자보상배율): {fin.interest_coverage.value}"
        + (
            f" (unevaluated: {fin.interest_coverage.reason})"
            if fin.interest_coverage.reason
            else "x"
        ),
        f"revenue trend (매출추세): {fin.revenue_trend.value}"
        + (f" (unevaluated: {fin.revenue_trend.reason})" if fin.revenue_trend.reason else "%"),
    ]
    if missing.has_gaps:
        summary_parts.append(
            f"Missing bank-policy inputs: recognition_ratio={missing.recognition_ratio}, "
            f"caps={missing.caps}."
        )

    output = ProcessingSubagentOutput(
        narrative=" ".join(summary_parts),
        fin=fin,
        findings=findings,
        violations=violations,
        confidence=conf,
        missing_policy_inputs=missing,
    )
    PROCESSED.append(fin)
    PROCESSED_OUTPUTS.append(output)
    return output.model_dump_json(indent=2)


@tool
def assess_risk(
    case_dir: str,
    recognition_ratio: dict[str, float] | None = None,
    cap_single: int | None = None,
    cap_group: int | None = None,
) -> str:
    """Compute V-26 recognized collateral (담보인정가액) and V-27 limit headroom (여신한도 여유).

    Returns a JSON object with `collateral` (`DerivedCollateral`), `limit`
    (`DerivedLimit`), `confidence` (`AgentConfidence`), and `missing_policy_inputs`
    (`MissingPolicyInputs`).
    """
    built = _with_policy(case_dir, recognition_ratio, cap_single, cap_group)
    collateral, limit = derive_risk(built)
    conf = risk_confidence(collateral, limit)
    missing = inspect_missing_policy_inputs(built)
    ASSESSED.append((collateral, limit))
    payload = {
        "collateral": collateral.model_dump(mode="json"),
        "limit": limit.model_dump(mode="json"),
        "confidence": conf.model_dump(mode="json"),
        "missing_policy_inputs": missing.model_dump(mode="json"),
    }
    import json

    return json.dumps(payload, ensure_ascii=False, indent=2)


@tool
def check_policies(
    case_dir: str,
    recognition_ratio: dict[str, float] | None = None,
    cap_single: int | None = None,
    cap_group: int | None = None,
) -> str:
    """Evaluate every bank policy threshold in `policy_config.yaml` and R-50 routing.

    Returns a JSON object containing `flags` (`list[Evidence]`), `route`, `queue`,
    `routing_reason`, and `unevaluated`.
    """
    built = _with_policy(case_dir, recognition_ratio, cap_single, cap_group)
    fin = derive_fin(built)
    collateral, limit = derive_risk(built)
    derived = Derived(fin=fin, collateral=collateral, limit=limit)
    flags = check_policy(built, derived)
    FLAGGED.append(flags)

    p_conf = processing_confidence(built, fin, screen_industry(built)[1])
    r_conf = risk_confidence(collateral, limit)
    violations = _check_balance_invariants(built)
    queue, routing_reason = route_case(
        built,
        derived,
        confidences=[p_conf.confidence, r_conf.confidence],
        violations=violations,
    )
    payload = {
        "flags": [f.model_dump(mode="json") for f in flags],
        "route": _route_amount(built.application.amount),
        "queue": queue,
        "routing_reason": routing_reason,
        "unevaluated": _unevaluated(derived),
    }
    import json

    return json.dumps(payload, ensure_ascii=False, indent=2)


@tool
def submit_recommendation(
    verdict: Literal["pass", "conditional", "fail"],
    rationale: str,
    evidence: list[str],
    case_dir: str | None = None,
) -> str:
    """Submit a structured `Recommendation` to the human credit analyst (Stage 6) and return `RiskSubagentOutput` JSON.

    The analyst decides at the terminal (`approve`, `conditional`, `return`, `decline`),
    and their binding `Decision` is returned alongside the `Recommendation` in a
    validated `RiskSubagentOutput` JSON payload.
    """
    route_val: Literal["branch", "hq", "credit_committee"] = "branch"
    queue_val: Literal["analyst", "branch", "hq", "credit_committee"] = "analyst"
    routing_reason: list[str] = []
    unevaluated: list[str] = []
    collateral: DerivedCollateral | None = ASSESSED[-1][0] if ASSESSED else None
    limit: DerivedLimit | None = ASSESSED[-1][1] if ASSESSED else None
    flags: list[Evidence] = FLAGGED[-1] if FLAGGED else []
    r_conf: AgentConfidence | None = (
        risk_confidence(collateral, limit) if (collateral and limit) else None
    )

    if case_dir is not None:
        built = _with_policy(case_dir)
        fin = PROCESSED[-1] if PROCESSED else derive_fin(built)
        if collateral is None or limit is None:
            collateral, limit = derive_risk(built)
            r_conf = risk_confidence(collateral, limit)
        derived = Derived(fin=fin, collateral=collateral, limit=limit)
        if not FLAGGED:
            flags = check_policy(built, derived)
        p_conf = processing_confidence(built, fin, screen_industry(built)[1])
        violations = _check_balance_invariants(built)
        route_val = _route_amount(built.application.amount)
        queue_val, routing_reason = route_case(
            built,
            derived,
            confidences=[p_conf.confidence, r_conf.confidence if r_conf else None],
            violations=violations,
        )
        unevaluated = _unevaluated(derived)

    rec = Recommendation(
        verdict=verdict,
        rationale=rationale,
        evidence=evidence,
        route=route_val,
        queue=queue_val,
        routing_reason=routing_reason,
        unevaluated=unevaluated,
    )
    RECOMMENDED.append(rec)

    print(f"\n--- recommendation: {rec.verdict} (route: {rec.route}, queue: {rec.queue}) ---")
    print(rec.rationale)
    for item in rec.evidence:
        print(f"  - {item}")

    while (
        outcome := input(f"\ndecision [{' / '.join(OUTCOMES)}]\n> ").strip().lower()
    ) not in OUTCOMES:
        print(f"one of: {', '.join(OUTCOMES)}")

    note = input("note (optional)\n> ").strip()
    decision = Decision(outcome=outcome, note=note, recommendation=rec)
    DECIDED.append(decision)

    risk_output = RiskSubagentOutput(
        narrative=(
            f"Recommendation ({rec.verdict} -> {rec.route}, queue {rec.queue}): "
            f"{rec.rationale}. Analyst decision: {decision.outcome}"
            + (f" — {decision.note}" if decision.note else ".")
        ),
        status="completed",
        missing_policy_inputs=None,
        collateral=collateral,
        limit=limit,
        flags=flags,
        confidence=r_conf,
        recommendation=rec,
        decision=decision,
    )
    RISK_OUTPUTS.append(risk_output)
    return risk_output.model_dump_json(indent=2)


# --- Prompts & Subagent Specifications ---------------------------------------

sys_msg = """
You are a helping assistant for a credit underwriting officer.

Always reply in ENGLISH, and write every domain term as ENGLISH (한국어) —
debt ratio (부채비율), appraised value (감정평가액), tax base (과세표준).

You communicate with your subagents (`processing_agent` and `risk_agent`) using
BOTH natural-language conversation AND strict Pydantic JSON schemas:
- Each subagent returns a validated JSON object conforming to its Pydantic
  `response_format` (`ProcessingSubagentOutput` or `RiskSubagentOutput`), which
  includes a conversational `narrative` alongside the exact structured figures.
- Never retype, round, or invent a figure. Pass the case folder path and rely on
  the Pydantic schemas and `record_policy_overrides` tool for all numbers.

Workflow:
1. Delegate the case folder to `processing_agent` to build the case, compute
   financial ratios (`DerivedFin`), check Stage 3 tenor findings and balance-sheet
   invariants, and inspect `missing_policy_inputs`.
2. Check `missing_policy_inputs` in the `ProcessingSubagentOutput` JSON returned
   by `processing_agent`. If any recognition ratio (담보인정비율) or lending
   limit (여신한도) is listed as missing:
   - Ask the officer for each missing figure using `ask_officer` (one value per
     call, naming the unit: whole 원 for an amount, a fraction for a ratio).
   - Immediately validate and store the officer's answers by calling
     `record_policy_overrides`.
3. Delegate the case folder (and any validated `PolicyOverrides` JSON) to
   `risk_agent` for collateral (담보), lending-limit (여신한도), policy flags,
   recommendation, and the Stage 6 analyst decision.
4. Report the final outcome using only the figures returned in the subagents'
   Pydantic schemas. Never explain how a figure was calculated (no formula, no
   arithmetic).
"""

processing_agent = {
    "name": "processing_agent",
    "description": (
        "Turns one filled case form into a `CreditCase`, computes L2 ratios "
        "(`DerivedFin`), Stage 3 findings, Agent 4 invariants, and V-30 "
        "confidence, and returns a hybrid `ProcessingSubagentOutput` Pydantic "
        "schema (both conversational `narrative` and structured figures)."
    ),
    "system_prompt": (
        "You are a processing agent for credit underwriting.\n\n"
        "Call `build_case` once with the case folder you were given. It reads "
        "the form itself and returns a JSON payload matching "
        "`ProcessingSubagentOutput`.\n\n"
        "Populate your structured response (`ProcessingSubagentOutput`) using "
        "the exact JSON fields returned by `build_case` (`fin`, `findings`, "
        "`violations`, `confidence`, `missing_policy_inputs`), and write a "
        "clear conversational `narrative` in ENGLISH (한국어) reporting the "
        "debt ratio (부채비율), interest coverage (이자보상배율), revenue trend "
        "(매출추세), VAT gap (부가세 매출 차이), and any missing bank-policy "
        "inputs. Name any null value as unevaluated with its exact reason."
    ),
    "tools": [build_case],
    "response_format": ProcessingSubagentOutput,
}

risk_agent = {
    "name": "risk_agent",
    "description": (
        "Calculates recognized collateral (담보인정가액) and lending-limit "
        "headroom (여신한도 여유), checks bank policy flags, submits the "
        "recommendation to the analyst, and returns a hybrid "
        "`RiskSubagentOutput` Pydantic schema (both conversational `narrative` "
        "and structured figures)."
    ),
    "system_prompt": (
        "You are a risk assessment agent for credit underwriting.\n\n"
        "Call `assess_risk` for the collateral and limit headroom figures, then "
        "`check_policies` for the policy flags and R-50 routing. Both take the "
        "case folder you were given and any bank-policy overrides "
        "(`recognition_ratio`, `cap_single`, `cap_group`).\n\n"
        "If `missing_policy_inputs` shows a missing recognition ratio "
        "(담보인정비율) or lending limit (여신한도) that the officer has not yet "
        "supplied, stop immediately without calling `submit_recommendation` and "
        "return `RiskSubagentOutput` with `status='needs_policy_inputs'` and "
        "`missing_policy_inputs` populated so the orchestrator can ask the "
        "officer.\n\n"
        "Otherwise, call `submit_recommendation` (`pass`, `conditional`, or "
        "`fail`, passing `case_dir` as well) to put your recommendation to the "
        "human credit analyst and record their Stage 6 decision:\n"
        "- fail if the borrower's exposure after this loan (기존 여신 + 신청금액) "
        "would exceed 20% of the bank's equity capital (자기자본) or breach the "
        "single-borrower limit;\n"
        "- fail if the group's exposure after this loan (계열 여신 + 신청금액) "
        "would exceed 25% of 자기자본 or breach the group limit;\n"
        "- never pass when RAROC is below its hurdle rate.\n"
        "Neither equity capital (자기자본) nor RAROC is in the case, and no tool "
        "computes them. State which regulatory test could not be run and submit "
        "`conditional` — never a `pass` you could not check.\n\n"
        "Populate your structured response (`RiskSubagentOutput`) with the exact "
        "Pydantic objects returned by the tools and write a concise "
        "conversational `narrative` in ENGLISH (한국어) without writing out "
        "any formula or arithmetic."
    ),
    "tools": [assess_risk, check_policies, submit_recommendation],
    "response_format": RiskSubagentOutput,
}


# --- Entrypoints -------------------------------------------------------------


def assemble_run_result(
    case_dir: Path,
    narrative: str = "",
) -> OrchestratorRunResult:
    """Assemble the structured `OrchestratorRunResult` from the validated tool outputs."""
    case_dir = Path(case_dir).resolve()
    built = _with_policy(case_dir)
    proc_out = PROCESSED_OUTPUTS[-1] if PROCESSED_OUTPUTS else None
    risk_out = RISK_OUTPUTS[-1] if RISK_OUTPUTS else None
    overrides = POLICY_OVERRIDES[-1] if POLICY_OVERRIDES else PolicyOverrides()

    fin = proc_out.fin if proc_out else (PROCESSED[-1] if PROCESSED else None)
    collateral = risk_out.collateral if risk_out else (ASSESSED[-1][0] if ASSESSED else None)
    limit = risk_out.limit if risk_out else (ASSESSED[-1][1] if ASSESSED else None)

    derived = (
        Derived(fin=fin, collateral=collateral, limit=limit)
        if (fin is not None and collateral is not None and limit is not None)
        else None
    )
    confidences: list[AgentConfidence] = []
    if proc_out and proc_out.confidence:
        confidences.append(proc_out.confidence)
    if risk_out and risk_out.confidence:
        confidences.append(risk_out.confidence)

    return OrchestratorRunResult(
        case_dir=case_dir,
        narrative=narrative,
        case=built,
        processing=proc_out,
        policy_overrides=overrides,
        risk=risk_out,
        derived=derived,
        confidences=confidences,
    )


def orchestrator(
    case_dir: Path,
    thread_id: str | None = None,
    callbacks: list | None = None,
) -> OrchestratorRunResult:
    """Run the `deepagents` multi-agent pipeline with hybrid conversation + Pydantic schemas.

    `thread_id` defaults to the case name; a repeat run needs its own, or it
    resumes the previous run's conversation from `CHECKPOINTER`.
    """
    reset_buffers()
    case_dir = Path(case_dir).resolve()
    case_context = load_input(case_dir)

    agent = create_deep_agent(
        model=init_chat_model(
            f"{model['provider']}:{model['identifier']}", **model.get("parameters", {})
        ),
        system_prompt=sys_msg,
        tools=[load_case_input, ask_officer, record_policy_overrides],
        subagents=[processing_agent, risk_agent],
        state_schema=OrchestratorState,
        checkpointer=CHECKPOINTER,
    )

    response = agent.invoke(
        {
            "case_dir": str(case_dir),
            "messages": [
                {
                    "role": "user",
                    "content": (
                        f"Case folder: {case_dir}\n\n"
                        f"{case_context.model_dump_json(indent=2)}"
                    ),
                }
            ],
        },
        config={
            "configurable": {"thread_id": thread_id or case_dir.name},
            "callbacks": callbacks or [],
        },
    )

    final_narrative = ""
    for m in response["messages"]:
        m.pretty_print()
        # `.text`, not `str(content)`: Gemini's content is a list of blocks, and
        # stringifying it puts the encoded thought signature into the report.
        if getattr(m, "type", None) == "ai" and m.text:
            final_narrative = m.text

    return assemble_run_result(case_dir, narrative=final_narrative)


if __name__ == "__main__":
    named = sys.argv[1] if len(sys.argv) > 1 else input("Enter the case dir: ").strip()

    result = orchestrator(case_folder(named))

    # What each tool actually returned, not what the model said about it.
    # "never called" means the figures in the report above were the model's own.
    print("\n=== build_case (ProcessingSubagentOutput) ===")
    print(
        result.processing.model_dump_json(indent=2)
        if result.processing
        else "never called"
    )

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
