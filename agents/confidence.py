"""V-30 `agents[i].confidence` — how far each agent's own output can be trusted.

INV-3: "Every agent output must carry rationale (structured evidence) and
confidence. Outputs without them are rejected by the Orchestrator."

Two rules shape everything here.

**Never a model's self-report.** The manuscript is explicit — "NOT LLM
self-report alone". A confidence is computed from checks that can fail: the
balance-sheet identities in `eval.score`, and the share of a contract that came
back populated. A model claiming its own work is good is not evidence.

**A correct abstention is not low confidence.** 에이유씨 is in 자본잠식, so
`debt_ratio` has no value — and that is the right answer, not a failure. A naive
evaluated-over-attempted score would read 5/6 for that case, fall under the
manuscript's `confidence_min: 0.85`, and route a working pipeline to a human.
`DerivedValue.cause` separates the two: `input` means an operand did not arrive,
`domain` means the operands were sound and the answer is genuinely undefined.

Both functions read a finished contract rather than instrumenting an agent,
which is what keeps this module free of LangChain, pdfplumber, and the DART
client — `credit_eval_agent` imports it without dragging the extraction stack in
behind it. See PROJECT_SPEC §2.
"""

from typing import Literal

from pydantic import BaseModel, Field

from eval.score import check

from .schema import CreditCase, Derived

# The manuscript's R-53 routing threshold (policy_config.yaml, TBD-owned).
# Recorded so the number has one home; nothing here routes on it — §13.
CONFIDENCE_MIN = 0.85


class Evidence(BaseModel):
    """One structured check behind a confidence score — INV-3's rationale."""

    name: str
    status: Literal["pass", "fail", "skip"]
    detail: str = ""


class AgentConfidence(BaseModel):
    """V-30 for one agent, with the evidence for reading it.

    `confidence` is the product of `factors`; a factor that could not be
    computed leaves `confidence` None with a `reason` rather than 0.0. Zero
    asserts "certainly wrong" where the truth is "unknown", and every other
    variable in this repo already holds that line.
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


def processing_confidence(case: CreditCase) -> AgentConfidence:
    """V-30 for the processing agent — did the filing read cleanly?

    Two factors. `rule_check` is the balance-sheet identities: they are the only
    check in this pipeline that can catch a wrong number rather than a missing
    one, since 자산 = 부채 + 자본 fails the moment a sign or a column is misread.
    `extraction` is how much of the statement contract came back populated.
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

    if not case.fin.statements:
        return _score("processing", {}, rationale, reason="no statements to check")

    # 주석 coverage is evidence, not a factor: a company can legitimately have
    # no guarantees, and scoring that down would punish a true reading.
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

    if not factors:
        return _score(
            "processing", {}, rationale,
            reason="no evaluable identity and no statement fields",
        )
    return _score("processing", factors, rationale)


def eval_confidence(derived: Derived) -> AgentConfidence:
    """V-30 for the credit-eval agent — did every variable it tried resolve?

    A variable that abstained for a `domain` reason counts as a success: the
    inputs were sound and the answer is genuinely undefined, which is the
    pipeline working. Only an `input` abstention is a quality signal.
    """
    rationale: list[Evidence] = []
    resolved = attempted = 0

    for layer in Derived.model_fields:
        for name, value in getattr(derived, layer).model_dump().items():
            attempted += 1
            label = f"{layer}.{name}"

            if value["value"] is not None:
                resolved += 1
                rationale.append(Evidence(name=label, status="pass"))
                continue

            if value.get("cause") == "domain":
                resolved += 1
                rationale.append(
                    Evidence(name=label, status="pass", detail=value["reason"] or "")
                )
            else:
                rationale.append(
                    Evidence(
                        name=label,
                        status="fail",
                        detail=value["reason"] or "abstained with no reason",
                    )
                )

    if not attempted:
        return _score("credit_eval", {}, rationale, reason="no variables derived")
    return _score("credit_eval", {"evaluated": resolved / attempted}, rationale)
