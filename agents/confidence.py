"""V-30 — how far each agent's own output can be trusted.

INV-3: "Every agent output must carry rationale (structured evidence) and
confidence. Outputs without them are rejected by the Orchestrator."

Two rules shape it. **Never a model's self-report** — the manuscript says "NOT
LLM self-report alone", so every factor is a check that can fail. **A correct
abstention is not low confidence** — `DerivedValue.cause` separates `input` (an
operand did not arrive) from `domain` (the answer is genuinely undefined), and
only `input` counts against.
"""

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from eval.score import check

from .utils import load_config

from .schema import (
    CreditCase,
    DerivedCollateral,
    DerivedFin,
    DerivedLimit,
    IndustryScreen,
)

# R-53's routing threshold moved to `policy_config.yaml` (thresholds.confidence_min)
# once `tools.policy.route` began reading it. Re-exported here, not redefined,
# because two copies of a threshold is the drift INV-4 exists to prevent.
CONFIDENCE_MIN = load_config(
    Path(__file__).resolve().parent.parent / "policy_config.yaml"
)["thresholds"]["confidence_min"]["value"]


class Evidence(BaseModel):
    """One named check and its outcome — INV-3's unit of rationale.

    `warn` is for permitted-with-conditions: a watch-list sector or a policy
    flag. `fail` would report a decline nobody made.
    """

    name: str
    status: Literal["pass", "fail", "warn", "skip"]
    detail: str = ""


class AgentConfidence(BaseModel):
    """V-30 for one agent, with the evidence for reading it.

    `confidence` is the product of `factors`. No factors leaves it None with a
    `reason`, never 0.0 — zero asserts "certainly wrong" where the truth is
    "unknown".
    """

    agent: str  # "processing" | "credit_eval"
    confidence: float | None
    factors: dict[str, float] = Field(default_factory=dict)
    rationale: list[Evidence] = Field(default_factory=list)
    reason: str | None = None  # set only when `confidence` is None


def _score(agent: str, factors: dict[str, float], rationale: list[Evidence],
           reason: str | None = None) -> AgentConfidence:
    """Multiply the factors, or abstain if there are none."""
    if reason is not None or not factors:
        return AgentConfidence(
            agent=agent, confidence=None, factors=factors, rationale=rationale,
            reason=reason or "no evaluable factor",
        )
    product = 1.0
    for value in factors.values():
        product *= value
    return AgentConfidence(
        agent=agent,
        confidence=round(product, 4),
        factors={k: round(v, 4) for k, v in factors.items()},
        rationale=rationale,
    )


def processing_confidence(
    case: CreditCase,
    fin: DerivedFin | None = None,
    screen: IndustryScreen | None = None,
) -> AgentConfidence:
    """V-30 for the processing agent — stages 0 to 3, in one score.

    Four factors: `rule_check` (the balance-sheet identities — the only check
    that catches a *wrong* number, not a missing one), `extraction` (how much of
    the contract came back populated), `derived` (how many L2 variables
    resolved), `citation` (whether the 업종 screen's quote was really there).

    `fin` and `screen` are optional; a factor never computed is absent rather
    than assumed perfect.
    """
    rationale: list[Evidence] = []
    passed = failed = 0
    filled = total = 0

    for statement in sorted(case.fin.statements, key=lambda s: s.fy, reverse=True):
        for result in check(statement.balance_sheet.model_dump()):
            rationale.append(
                Evidence(
                    name=f"FY{statement.fy}:{result.name}",
                    status=result.status,
                    detail=result.detail,
                )
            )
            # A skip means the identity was unevaluable, not false (§9), so it
            # is excluded from the denominator rather than counted against.
            if result.status == "pass":
                passed += 1
            elif result.status == "fail":
                failed += 1

        for block in (statement.balance_sheet, statement.income_statement):
            fields = block.model_dump()
            filled += sum(1 for v in fields.values() if v is not None)
            total += len(fields)

    # No early return on empty statements: L2 was still attempted, and all four
    # abstaining is a real signal. 주석 coverage is evidence, not a factor — a
    # company can legitimately have no guarantees.
    rationale.append(
        Evidence(
            name="notes:guarantee",
            status="pass" if case.guarantee is not None else "skip",
            detail="" if case.guarantee is not None else "no 우발채무와 약정사항 read",
        )
    )
    rationale.append(
        Evidence(
            name="notes:collateral",
            status="pass" if case.collateral else "skip",
            detail="" if case.collateral else "no 담보 rows read",
        )
    )

    factors: dict[str, float] = {}
    if passed + failed:
        factors["rule_check"] = passed / (passed + failed)
    if total:
        factors["extraction"] = filled / total

    if fin is not None:
        resolved, attempted = _resolved(fin, "fin", rationale)
        if attempted:
            factors["derived"] = resolved / attempted

    if screen is not None:
        cited = citation_evidence(screen, case.corp.business_purpose or "")
        rationale.append(cited)
        factors["citation"] = 1.0 if cited.status == "pass" else 0.0

    if not factors:
        return _score(
            "processing", {}, rationale,
            reason="nothing evaluable: no identity, no statement field, and no "
            "derived variable attempted",
        )
    return _score("processing", factors, rationale)


def _resolved(layer, label: str, rationale: list[Evidence]) -> tuple[int, int]:
    """Count a layer's members as resolved. A `domain` abstention counts as
    resolved — the answer is genuinely undefined, which is the pipeline working."""
    resolved = attempted = 0
    for name, value in layer.model_dump().items():
        attempted += 1
        tag = f"{label}.{name}"

        if value["value"] is not None:
            resolved += 1
            rationale.append(Evidence(name=tag, status="pass"))
        elif value.get("cause") == "domain":
            resolved += 1
            rationale.append(
                Evidence(name=tag, status="pass", detail=value["reason"] or "")
            )
        else:
            rationale.append(
                Evidence(
                    name=tag,
                    status="fail",
                    detail=value["reason"] or "abstained with no reason",
                )
            )
    return resolved, attempted


def _squash(text: str) -> str:
    """Whitespace-insensitive, so a rewrapped quote still matches its source."""
    return re.sub(r"[\s\u3000\xa0]+", "", text)


def citation_evidence(screen: IndustryScreen, source: str) -> Evidence:
    """Is the 업종 screen's quote actually in the text it was shown?

    A quote that is not there is a fabricated judgement — the one way a
    model-backed screen fails where a table cannot. It does not check the
    *conclusion*: a real quote can still be read into the wrong tier.
    """
    quoted = _squash(screen.evidence)
    found = bool(quoted) and quoted in _squash(source)
    return Evidence(
        name="industry:citation",
        status="pass" if found else "fail",
        detail=(
            f"quoted {screen.evidence!r} from {screen.source}"
            if found
            else f"{screen.evidence!r} does not appear in the text the model was "
            "given — the judgement cites something that was not there"
        ),
    )


def risk_confidence(
    collateral: DerivedCollateral, limit: DerivedLimit
) -> AgentConfidence:
    """V-30 for the risk agent — did stage 4's two variables resolve?

    One factor: there is no identity V-26 and V-27 must satisfy, so the only
    checkable thing is whether each produced an answer or said why not.
    """
    rationale: list[Evidence] = []
    resolved = attempted = 0
    for layer, label in ((collateral, "collateral"), (limit, "limit")):
        got, tried = _resolved(layer, label, rationale)
        resolved += got
        attempted += tried

    if not attempted:
        return _score("risk", {}, rationale, reason="no variables derived")
    return _score("risk", {"evaluated": resolved / attempted}, rationale)


def enforce_confidence(reports: list[AgentConfidence]) -> list[AgentConfidence]:
    """INV-3 (R4): reject any agent output lacking confidence+rationale or a reason.

    Shared by both `orchestrator.run` and `graph.confidence` so the live graph
    build enforces the same runtime boundary as the plain stage composer.
    """
    if not reports:
        raise ValueError("INV-3: no agent confidence reports produced")
    for report in reports:
        if report.confidence is None and not report.reason:
            raise ValueError(
                f"INV-3: {report.agent} reported no confidence and no reason"
            )
        if report.confidence is not None and not report.rationale:
            raise ValueError(
                f"INV-3: {report.agent} reported a confidence with no rationale"
            )
    return reports
