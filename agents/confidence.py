"""V-30 `agents[i].confidence` — how far each agent's own output can be trusted.

INV-3: "Every agent output must carry rationale (structured evidence) and
confidence. Outputs without them are rejected by the Orchestrator."

Two rules shape everything here.

**Never a model's self-report.** The manuscript is explicit — "NOT LLM
self-report alone". A confidence is computed from checks that can fail: the
balance-sheet identities in `eval.score`, and the share of a contract that came
back populated. A model claiming its own work is good is not evidence.

**A correct abstention is not low confidence.** 에이유씨 is in capital erosion
(자본잠식), so `debt_ratio` has no value — and that is the right answer, not a
failure. A naive evaluated-over-attempted score would read 5/6 for that case,
fall under the manuscript's `confidence_min: 0.85`, and route a working
pipeline to a human.
`DerivedValue.cause` separates the two: `input` means an operand did not arrive,
`domain` means the operands were sound and the answer is genuinely undefined.

Both functions read a finished contract rather than instrumenting an agent,
which is what keeps this module free of LangChain, pdfplumber, and the DART
client — `credit_eval_agent` imports it without dragging the extraction stack in
behind it. See PROJECT_SPEC §2.
"""

import re
from typing import Literal

from pydantic import BaseModel, Field

from eval.score import check

from .schema import CreditCase, Derived, IndustryScreen

# The manuscript's R-53 routing threshold (policy_config.yaml, TBD-owned).
# Recorded so the number has one home; nothing here routes on it — §13.
CONFIDENCE_MIN = 0.85


class Evidence(BaseModel):
    """One named check and its outcome — INV-3's unit of rationale.

    Shared with `case_handling`, whose filters are the same shape: a check that
    can pass, fail, or not apply. Kept here because V-30 was the first thing to
    need it, not because it is only about confidence.

    `warn` exists for the bank's watch list, which is neither outcome the other
    three cover: a watch-list sector is *permitted*, with elevated review and
    reduced advance rates. Calling it `fail` would report a decline the bank did
    not make, and `pass` would lose the review. Nothing in this module emits one
    — every status here comes from `eval.score.check` — so no confidence factor
    has to interpret it.
    """

    name: str
    status: Literal["pass", "fail", "warn", "skip"]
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
    one, since assets = liabilities + equity (자산 = 부채 + 자본) fails the
    moment a sign or a column is misread. `extraction` is how much of the
    statement contract came back populated.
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

    # Notes (주석) coverage is evidence, not a factor: a company can
    # legitimately have no guarantees, and scoring that down would punish a
    # true reading.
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


def _squash(text: str) -> str:
    """Whitespace-insensitive form, for comparing a quote against its source.

    A filing's text arrives with the line breaks and wide spaces the document
    printed, and a model reproducing a span rarely reproduces those. Comparing
    raw would fail an honest quote, which would make the check useless — it
    would fire on every case and separate nothing.
    """
    return re.sub(r"[\s　\xa0]+", "", text)


def industry_confidence(screen: IndustryScreen, source: str) -> AgentConfidence:
    """V-30 for the industry (업종) screen — is its quote actually in the source?

    One factor, and deliberately not the model's own opinion of its answer. A
    tier is a judgement and there is no arithmetic identity to check it against,
    so the checkable thing is the citation: `IndustryScreen.evidence` claims to
    be a span of the text the model was given, and a span either appears there
    or it was invented. Fabricating the quote is the specific way a model-backed
    screen fails where a lookup table cannot, so it is the specific thing
    measured.

    Scoring the citation does not score the *conclusion* — a real quote can
    still be read into the wrong tier. It bounds the damage rather than
    eliminating it, which is why nothing routes on this (§13).
    """
    quoted = _squash(screen.evidence)
    found = bool(quoted) and quoted in _squash(source)

    rationale = [
        Evidence(
            name="citation",
            status="pass" if found else "fail",
            detail=(
                f"quoted {screen.evidence!r} from {screen.source}"
                if found
                else f"{screen.evidence!r} does not appear in the text the model "
                "was given — the judgement cites something that was not there"
            ),
        ),
        # Evidence, not a factor. A screen keyed on the registered industry code
        # (업종코드) is weaker than one reading the company's own words, but it
        # is not wrong, and scoring it down would punish a filing that stated no
        # purpose rather than the screen that coped with it.
        Evidence(
            name="source",
            status="pass" if screen.source == "business_purpose" else "skip",
            detail=f"decided on {screen.source}",
        ),
    ]

    return _score("industry", {"citation": 1.0 if found else 0.0}, rationale)
