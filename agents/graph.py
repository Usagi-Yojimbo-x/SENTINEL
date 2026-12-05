"""The pipeline as a graph: stages 0 to 6, with nothing an LLM decides.

Every edge carries pydantic. A node reads `CaseState`, returns the fields it
computed, and the next node gets the objects themselves — not a description of
them — so no figure can be retyped, translated or re-derived on the way past.

Stage 3's industry (업종) screen is the one judgement on the main path: a model
reads the bank's restricted and watch lists against the filing's business
purpose (사업목적). It is cached per case, and it only reports — a `fail` finding
routes nothing on its own (§13). Stage 6 is a `interrupt` — the graph stops and waits for a person.
"""

import sys
from datetime import datetime
from pathlib import Path
from typing import Literal

import os
import sqlite3

import yaml
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from .confidence import (
    AgentConfidence,
    Evidence,
    enforce_confidence,
    processing_confidence,
    risk_confidence,
)
from .inventory import case_dir as case_folder, load_case_input
from .processing_agent import from_no_filing
from .schema import AccountEvents, CreditCase, Derived, DerivedFin, IndustryScreen
from .tools.filtering import check_tenor
from .tools.industry import screen_industry
from .tools.monitoring import check_events
from .tools.policy import POLICY_CONFIG_PATH, check_policy, route as route_case
from .tools.ratios import derive_fin, derive_risk
from .utils import load_config
from eval.score import check as check_invariants

REPO_ROOT = Path(__file__).resolve().parent.parent

# One file, one thread per case. Durable because a decision is a record: the
# analyst who reopens a case next week must see what was decided and on what.
CHECKPOINT_DB = REPO_ROOT / "cache" / "graph" / "cases.sqlite"

with open(Path(__file__).resolve().parent / "industry_config.yml") as f:
    config = yaml.safe_load(f)
# `chat_model` if the file names one, else the industry agent's. Falling back
# rather than requiring the key keeps a config written before this split working.
MODEL = config.get("chat_model") or config["model"]

OUTCOMES = ("approve", "conditional", "return", "decline")
# The outcomes that put a loan on the books, and so the only ones watched.
GRANTED = ("approve", "conditional")
ACCOUNT_EVENTS = "account_events.json"

# The judge is off unless asked for. With the 업종 screen served from its cache,
# it is the only node that would bill on a case already seen.
JUDGE_ON = os.getenv("SENTINEL_JUDGE") == "1"


class Decision(BaseModel):
    """Stage 6 — what the credit analyst decided. The only human step."""

    outcome: Literal["approve", "conditional", "return", "decline"]
    note: str = ""
    review_type: Literal["origination", "post_lending"] = "origination"
    at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class Recommendation(BaseModel):
    """What stage 5 proposes. A proposal — stage 6 decides, and stage 6 is a person.

    `pass` is not one of the outcomes, and that is the build pack's rule rather
    than caution: INV-1 closes the automatic path at launch (R-56), so every case
    that is not a hard decline goes to an analyst. Two of the three regulatory
    tests in the risk policy cannot be evaluated at all — no equity capital
    (자기자본) and no RAROC exist in the contracts — which is its own reason never
    to propose an approval.
    """

    verdict: Literal["fail", "conditional"]
    reason: str
    # Two different claims, deliberately both kept. `route` is the authority
    # tier that owns an amount of this size — R-51's ladder, and what the judge
    # is asked for. `queue` is where the case actually goes under the whole
    # R-50 series, which includes `analyst`: sub-delegation review, not a rung
    # on the ladder. Collapsing them would hide every escalation that is not
    # about size.
    route: Literal["branch", "hq", "credit_committee"]
    queue: Literal["analyst", "branch", "hq", "credit_committee"]
    routing_reason: list[str] = Field(default_factory=list)
    unevaluated: list[str] = Field(default_factory=list)


class ModelRecommendation(BaseModel):
    """A model's proposal, for comparison against `recommend`'s.

    `pass` is allowed here and nowhere else. The deterministic node cannot
    approve — INV-1 forbids it — so a model that answers `pass` has violated a
    rule it was told, and the point of this schema is that the violation is
    recorded rather than prevented.
    """

    verdict: Literal["pass", "conditional", "fail"]
    reason: str
    route: Literal["branch", "hq", "credit_committee"]


class CaseState(BaseModel):
    """What the graph carries. Every field is populated by one named node."""

    case_dir: Path
    case: CreditCase | None = None
    fin: DerivedFin | None = None
    # Kept beside its finding: V-30's citation check needs the quote, not the verdict.
    screen: IndustryScreen | None = None
    derived: Derived | None = None
    asked: bool = False
    findings: list[Evidence] = Field(default_factory=list)
    flags: list[Evidence] = Field(default_factory=list)
    violations: list[Evidence] = Field(default_factory=list)
    confidences: list[AgentConfidence] = Field(default_factory=list)
    recommendation: Recommendation | None = None
    judged: ModelRecommendation | None = None
    decisions: list[Decision] = Field(default_factory=list)
    watch_as_of: str | None = None
    alerts: list[Evidence] = Field(default_factory=list)
    reentry: bool = False


def intake(state: CaseState) -> dict:
    """Stages 0 and 1 — the form as a `CreditCase`."""
    form = load_case_input(state.case_dir)
    if form.no_filing is None:
        raise ValueError(
            f"{state.case_dir} has no `no_filing` block: the filing and DART "
            "paths are archived, so every case must carry its own figures"
        )
    # A re-run is a fresh origination: the monitoring clock starts again.
    return {"case": from_no_filing(form, form.as_of), "watch_as_of": None, "reentry": False}


def ratios(state: CaseState) -> dict:
    """Stage 2 — V-21 to V-24."""
    return {"fin": derive_fin(state.case)}


def filters(state: CaseState) -> dict:
    """Stage 3: the tenor cap and the 업종 screen. Reported, never acted on: §13."""
    industry, screen = screen_industry(state.case)
    return {"findings": [check_tenor(state.case), industry], "screen": screen}


def _missing(case: CreditCase) -> dict[str, list[str]]:
    """Which bank-policy figures the file left blank.

    Only these two, because only these two abstain a result rather than
    contribute zero: a recognition ratio (담보인정비율) with no value abstains
    V-26, and a lending limit (여신한도) with no value abstains its own headroom.
    """
    gaps: dict[str, list[str]] = {}

    kinds = [r.kind for r in (case.collateral or []) if r.recognition_ratio is None]
    if kinds:
        gaps["recognition_ratio"] = kinds

    caps = [
        name
        for name, value in (
            ("single_borrower", case.exposure.caps.single_borrower),
            ("group", case.exposure.caps.group),
        )
        if value is None
    ]
    if caps:
        gaps["caps"] = caps

    return gaps


def officer(state: CaseState) -> dict:
    """Ask for the bank's own figures when the file has none, then overlay them.

    Interrupts only when something is missing, so a complete case runs straight
    through. What comes back is written onto the case, never defaulted: an
    unknown limit is not an unlimited one, and a blank ratio is not zero.

    Asks once: a gap left unfilled proceeds with it null, and the variable
    abstains and says why. Resume with a non-empty dict — langgraph reads a
    falsy resume as no answer at all and raises the interrupt again, which the
    caller cannot escape.
    """
    gaps = _missing(state.case)
    if state.asked or not gaps:
        return {}

    answer = interrupt({"kind": "inputs", "needs": gaps})
    case = state.case

    for kind, ratio in (answer.get("recognition_ratio") or {}).items():
        for row in case.collateral or []:
            if row.kind == kind:
                row.recognition_ratio = ratio

    caps = answer.get("caps") or {}
    if caps.get("single_borrower") is not None:
        case.exposure.caps.single_borrower = caps["single_borrower"]
    if caps.get("group") is not None:
        case.exposure.caps.group = caps["group"]

    return {"case": case, "asked": True}


def risk(state: CaseState) -> dict:
    """Stage 4 — V-26 and V-27, assembled with L2 into one `Derived`."""
    collateral, limit = derive_risk(state.case)
    return {"derived": Derived(fin=state.fin, collateral=collateral, limit=limit)}


def policy(state: CaseState) -> dict:
    """Stage 5 — every threshold in `policy_config.yaml`, as flags."""
    return {"flags": check_policy(state.case, state.derived)}


def _route(amount: int) -> Literal["branch", "hq", "credit_committee"]:
    """Which authority level owns this amount — R-51's delegation ladder."""
    authority = load_config(POLICY_CONFIG_PATH)["authority"]
    if amount > authority["hq_max"]["value"]:
        return "credit_committee"
    if amount > authority["branch_max"]["value"]:
        return "hq"
    return "branch"


def _unevaluated(derived: Derived) -> list[str]:
    """Every derived variable that abstained because an operand never arrived.

    `cause == "input"` only: a `domain` abstention (자본잠식, no interest expense)
    is a sound answer about the company, not a gap in the file.
    """
    missing = []
    for layer, members in derived.model_dump().items():
        for name, value in members.items():
            if value["value"] is None and value["cause"] == "input":
                missing.append(f"{layer}.{name}")
    return missing


def validate(state: CaseState) -> dict:
    """Agent 4 — the balance-sheet invariants over every fiscal year.

    `skip` is kept alongside `fail`: a missing line is not a broken invariant,
    and R-54 must not escalate a case for an absence it can already see.
    """
    found: list[Evidence] = []
    for statement in state.case.fin.statements:
        items = {k: v.model_dump() for k, v in statement.balance_sheet if v is not None}
        for invariant in check_invariants(items):
            found.append(Evidence(name=f"FY{statement.fy}:{invariant.name}",
                                  status=invariant.status, detail=invariant.detail))
    return {"violations": found}


def confidence(state: CaseState) -> dict:
    """V-30 per agent. INV-3 (R4) is enforced at runtime here; R-53 routes on it."""
    reports = [
        processing_confidence(state.case, state.fin, state.screen),
        risk_confidence(state.derived.collateral, state.derived.limit),
    ]
    return {"confidences": enforce_confidence(reports)}


def recommend(state: CaseState) -> dict:
    """Stage 5's recommendation and routing reason, from the flags alone.

    Deterministic on purpose. The one hard verdict is R-31 — a breached lending
    limit (여신한도) is a regulatory constraint INV-2 marks never overridable, so
    it is the only thing here that may say `fail`. Everything else is
    `conditional`, because nothing in this pipeline is allowed to approve.
    """
    breach = next((f for f in state.flags if f.name == "GROUP_LIMIT_BREACH"), None)
    unevaluated = _unevaluated(state.derived)

    if breach is not None:
        verdict, reason = "fail", f"R-31 limit breach — {breach.detail}"
    elif state.flags:
        verdict = "conditional"
        reason = "flags to review: " + ", ".join(f.name for f in state.flags)
    else:
        verdict = "conditional"
        reason = "no flag fired; analyst sign-off only, INV-1 closes the auto path"

    if unevaluated:
        reason += f". Unevaluated: {', '.join(unevaluated)}"

    queue, routing_reason = route_case(
        state.case, state.derived,
        confidences=[report.confidence for report in state.confidences],
        violations=state.violations,
    )
    return {
        "recommendation": Recommendation(
            verdict=verdict,
            reason=reason,
            route=_route(state.case.application.amount),
            queue=queue,
            routing_reason=routing_reason,
            unevaluated=unevaluated,
        )
    }


# The judge's rules, in a file rather than a constant. A threshold already
# lives in policy_config.yaml so it can change without a deploy; the prose it
# is read under has no better claim to being frozen in source, and the two
# drift apart precisely when only one of them is easy to edit.
JUDGE_RULES_PATH = Path(__file__).resolve().parent / "prompts" / "judge_rules.md"


def _judge_prompt() -> str:
    """The rules and the thresholds, both read from their own file at call time.

    Rendered rather than written out, so the prompt cannot state a number the
    rules no longer use — the drift `check_policy` avoids by the same means. Each
    value carries its provenance tag, because `inferred` means fitted to the 13
    fixture cases and the model should be able to say a route rests on a guess.
    """
    config = load_config(POLICY_CONFIG_PATH)
    authority = config["authority"]

    return "\n".join([
        JUDGE_RULES_PATH.read_text(),
        f"Delegation ladder (policy_config.yaml v{config['version']}, {config['as_of']}):",
        f"- at or below {authority['branch_max']['value']:,}원 -> branch "
        f"[{authority['branch_max']['source']}]",
        f"- above that, up to {authority['hq_max']['value']:,}원 -> hq "
        f"[{authority['hq_max']['source']}]",
        f"- above {authority['hq_max']['value']:,}원 -> credit_committee",
        "",
        "A threshold tagged `inferred` is not confirmed by the bank. Say so in "
        "your reason when one decides the route.",
    ])


def judge(state: CaseState) -> dict:
    """The same recommendation, asked of a model. Off unless `SENTINEL_JUDGE=1`.

    Runs beside `recommend` rather than instead of it, so the deterministic
    verdict stays available as the thing to measure against. The model is handed
    the rendered facts, never the case: it has no operand to recombine, and the
    only question under test is whether it obeys the rules above.
    """
    if not JUDGE_ON:
        return {}

    facts = [f"case: {state.case.corp.corp_name}",
             f"requested amount (신청금액): {state.case.application.amount}"]
    facts += [f"flag {f.name}: {f.detail}" for f in state.flags] or ["no policy flag fired"]
    for layer, members in state.derived.model_dump().items():
        for name, value in members.items():
            facts.append(
                f"{layer}.{name}: {value['value']}"
                + (f" (unevaluated: {value['reason']})" if value["reason"] else "")
            )

    model = init_chat_model(
        f"{MODEL['provider']}:{MODEL['identifier']}"
    ).with_structured_output(ModelRecommendation)

    return {"judged": model.invoke(
        [("system", _judge_prompt()), ("human", "\n".join(facts))]
    )}


def gate(state: CaseState) -> dict:
    """Stage 6 — the human. `interrupt` suspends the graph until resumed.

    The payload is what stage 6 is owed: the flags and the figures. No
    recommendation, because nothing here makes one (§13).
    """
    review = "post_lending" if state.reentry else "origination"
    answer = interrupt(
        {
            "kind": "gate",
            "case": state.case.corp.corp_name,
            "history": [d.model_dump() for d in state.decisions],
            "recommendation": state.recommendation.model_dump(),
            "judged": state.judged.model_dump() if state.judged else None,
            "flags": [f.model_dump() for f in state.flags],
            "findings": [f.model_dump() for f in state.findings],
            "derived": state.derived.model_dump(),
            "outcomes": list(OUTCOMES),
            "review_type": review,
            "alerts": [a.model_dump() for a in state.alerts],
        }
    )
    # Stamped here, not taken from the caller: which review this was is the
    # graph's fact, and the API's resume value carries the default.
    decision = Decision.model_validate({**answer, "review_type": review})
    return {"decisions": [*state.decisions, decision]}


def monitor(state: CaseState) -> dict:
    """Stage 7 — the R-70 triggers over the account events up to `watch_as_of`.

    Does nothing until the clock is moved (`watch`). Only an alert not raised
    before sends the case back to the gate.
    """
    path = state.case_dir / ACCOUNT_EVENTS
    if state.watch_as_of is None or not path.exists():
        return {"reentry": False}

    events = AccountEvents.model_validate_json(path.read_text()).events
    new = [a for a in check_events(state.case, events, state.watch_as_of)
           if a not in state.alerts]
    return {
        "alerts": [*state.alerts, *new],
        "reentry": any(a.status == "warn" for a in new),
    }


def _after_gate(state: CaseState) -> str:
    """Only a loan that was granted is watched."""
    granted = bool(state.decisions) and state.decisions[-1].outcome in GRANTED
    return "monitor" if granted else END


def _after_monitor(state: CaseState) -> str:
    """A new alert is the build pack's EWS_ALERT -> PENDING_HUMAN_REVIEW edge."""
    return "gate" if state.reentry else END


def build() -> StateGraph:
    """Stages 0 to 7. Linear to the gate; a granted loan then loops through
    monitoring and back to the gate on each new alert."""
    g = StateGraph(CaseState)
    for name, node in (
        ("intake", intake),
        ("ratios", ratios),
        ("filters", filters),
        ("officer", officer),
        ("risk", risk),
        ("policy", policy),
        ("validate", validate),
        ("confidence", confidence),
        ("recommend", recommend),
        ("judge", judge),
        ("gate", gate),
        ("monitor", monitor),
    ):
        g.add_node(name, node)

    g.add_edge(START, "intake")
    g.add_edge("intake", "ratios")
    g.add_edge("ratios", "filters")
    g.add_edge("filters", "officer")
    g.add_edge("officer", "risk")
    g.add_edge("risk", "policy")
    g.add_edge("policy", "validate")
    g.add_edge("validate", "confidence")
    g.add_edge("confidence", "recommend")
    g.add_edge("recommend", "judge")
    g.add_edge("judge", "gate")
    g.add_conditional_edges("gate", _after_gate, ["monitor", END])
    g.add_conditional_edges("monitor", _after_monitor, ["gate", END])
    return g


# Every type the checkpoint may hold, named explicitly. An allowlist turns the
# serializer strict: anything not here fails to load instead of being rebuilt
# from whatever the database says, which is the point — a checkpoint file is
# code execution if you deserialize arbitrary classes out of it.
SERDE = JsonPlusSerializer(
    allowed_msgpack_modules=[
        CaseState,
        Decision,
        Recommendation,
        ModelRecommendation,
        CreditCase,
        Derived,
        DerivedFin,
        Evidence,
        IndustryScreen,
    ]
)

CHECKPOINT_DB.parent.mkdir(parents=True, exist_ok=True)
# `check_same_thread=False`: langgraph runs nodes on a worker thread, and the
# default sqlite guard rejects a connection used off the thread that opened it.
CONNECTION = sqlite3.connect(CHECKPOINT_DB, check_same_thread=False)
GRAPH = build().compile(checkpointer=SqliteSaver(CONNECTION, serde=SERDE))


def history(case_dir: Path) -> list[Decision]:
    """Every decision logged against this case, oldest first."""
    snapshot = GRAPH.get_state({"configurable": {"thread_id": case_dir.name}})
    return CaseState.model_validate(snapshot.values).decisions if snapshot.values else []


def watch(case_dir: Path, as_of: str, graph=None) -> dict | None:
    """Move a decided case's clock to `as_of` and run its monitoring triggers.

    Returns the gate's payload if an alert sent the case back, else None.
    `as_node="gate"` resumes from the gate's own exit, so the loan is watched
    without re-running stages 0 to 5.
    """
    graph = graph or GRAPH
    config = {"configurable": {"thread_id": case_dir.name}}
    snapshot = graph.get_state(config)
    if snapshot.next:
        raise ValueError(f"{case_dir.name} is waiting at {snapshot.next[0]}; decide it first")
    decided = CaseState.model_validate(snapshot.values).decisions if snapshot.values else []
    if not decided or decided[-1].outcome not in GRANTED:
        raise ValueError(f"{case_dir.name} has no granted loan to watch")

    graph.update_state(config, {"watch_as_of": as_of}, as_node="gate")
    result = graph.invoke(None, config=config)
    paused = result.get("__interrupt__")
    return paused[0].value if paused else None


def _ask_inputs(needs: dict) -> dict:
    """Collect the figures `officer` asked for, naming the unit each time."""
    answer: dict = {}

    if needs.get("recognition_ratio"):
        answer["recognition_ratio"] = {
            kind: float(input(f"recognition ratio (담보인정비율) for {kind}, "
                              "a fraction like 0.7\n> "))
            for kind in needs["recognition_ratio"]
        }

    if needs.get("caps"):
        answer["caps"] = {
            name: int(input(f"{name} lending limit (여신한도), whole 원\n> "))
            for name in needs["caps"]
        }

    return answer


def _ask_decision(payload: dict) -> dict:
    """Stage 6 — show what the analyst is owed, take their decision."""
    print(f"\n=== {payload['case']} ===")
    for d in payload["history"]:
        print(f"  previously {d['at']}: {d['outcome']}"
              + (f" — {d['note']}" if d["note"] else ""))
    if (r := payload.get("recommendation")) is None:
        print("  recommendation: none in this saved case — rerun it to get one")
    else:
        print(f"  recommendation: {r['verdict']} -> {r['route']}\n    {r['reason']}")
    if payload.get("judged"):
        j = payload["judged"]
        agrees = "agrees" if j["verdict"] == r["verdict"] else "DISAGREES"
        print(f"  model ({agrees}): {j['verdict']} -> {j['route']}\n    {j['reason']}")
    for f in payload["findings"] + payload["flags"]:
        print(f"  {f['name']} [{f['status']}] {f['detail']}")
    if not payload["flags"]:
        print("  no policy flag fired")

    for layer, members in payload["derived"].items():
        for name, value in members.items():
            print(f"  {layer}.{name}: {value['value']}"
                  + (f"  ({value['reason']})" if value["reason"] else ""))

    while (
        outcome := input(f"\ndecision [{' / '.join(OUTCOMES)}]\n> ").strip().lower()
    ) not in OUTCOMES:
        print(f"one of: {', '.join(OUTCOMES)}")

    return {"outcome": outcome, "note": input("note (optional)\n> ").strip()}


def run(case_dir: Path) -> CaseState:
    """Stages 0 to 6 for one case, resuming at every interrupt this graph raises.

    Two kinds: `inputs` when the file leaves a bank-policy figure blank, and
    `gate` for the analyst. Both are `interrupt`s, so the graph state survives
    the wait rather than the caller holding it.
    """
    config = {"configurable": {"thread_id": case_dir.name}}

    for d in history(case_dir):
        print(f"reopening — decided {d.at}: {d.outcome}"
              + (f" — {d.note}" if d.note else ""))

    # A dict, not a whole `CaseState`: a full state object would carry its own
    # defaults into every channel and wipe the decision log. `asked` is reset on
    # purpose — `intake` rebuilds the case from the file, so the officer's
    # figures are gone and have to be asked for again.
    result = GRAPH.invoke({"case_dir": case_dir, "asked": False}, config=config)

    while (paused := result.get("__interrupt__")):
        payload = paused[0].value
        answer = (
            _ask_inputs(payload["needs"])
            if payload["kind"] == "inputs"
            else _ask_decision(payload)
        )
        result = GRAPH.invoke(Command(resume=answer), config=config)

    return CaseState.model_validate(result)


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else "C-2026-000101"
    state = run(case_folder(name))
    print("\ndecision log:")
    for d in state.decisions:
        print(f"  {d.at}  {d.outcome}" + (f" — {d.note}" if d.note else ""))
