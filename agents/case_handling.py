"""Intake checks over a finished `CreditCase` — one arithmetic, one judged.

Everything here reads a finished `CreditCase` and returns findings. Nothing
halts, routes, or approves: PROJECT_SPEC §13 says no decision layer is built,
and a filter that quietly blocked a case would be one.

The two checks cost different things, and the difference is worth stating
because this module used to promise it was free.

- `check_tenor` is arithmetic against a bank threshold. No model, no network.
- `screen_industry` is a judgement — the bank's restricted and watch lists
  against what the filing says the company does — so it calls a model and
  **bills on a cache miss**, once per case. It is cached on the same terms as
  every other paid response, in its own directory and under its own schema, so
  it can never collide with or invalidate the twelve extractions in
  `cache/llm/parsed`.

The lists are not a table here. Most of what they name is not a sector at all:
"unlicensed" lending is a licence, "speculative" acquisition is an intent, and a
sanctioned entity is an identity. None is expressible as an industry code
(업종코드), and a keyword list for them would either miss every case or fire on
every licensed lender — so the lists live in `industry_config.yml` and a model
reads them. See `IndustryScreen` for why the answer is checkable anyway.

`build_chain` comes from `processing_agent` because it is the chain builder, not
the processing stage — one copy, so the prompt format cannot drift between two.
`credit_eval_agent` does not import this module, so PROJECT_SPEC §2's boundary
is untouched.
"""

import hashlib
import json
from pathlib import Path

from .confidence import Evidence
from .processing_agent import build_chain
from .schema import CreditCase, IndustryScreen
from .utils import cache_key, cache_read, cache_write, load_config

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
INDUSTRY_CONFIG_PATH = HERE / "industry_config.yml"

# Its own directory, not cache/llm/parsed. Nothing here is regenerable for free.
INDUSTRY_CACHE_DIR = REPO_ROOT / "cache" / "llm" / "industry"

# TBD-E03 — "max tenor per purpose" — answered by the bank on 2026-09-07:
# working capital revolving 1 year, working capital amortising 3 years (5 with
# justification), facility 10 years. INV-4 puts thresholds in a versioned
# policy_config.yaml; that file does not exist yet (§13), so this dict is their
# one home until it does.
#
# Keyed on the purpose alone, and `PURPOSE` has exactly these members — a new
# purpose with no cap would fail `test_every_purpose_has_a_cap` rather than
# silently skip its own check.
TENOR_MAX_MONTHS: dict[str, int] = {
    "Working Capital Revolving": 12,
    "Working Capital Amortising": 36,
    "Facility": 120,
}

# "3 years, 5 with justification." The band above the cap is neither a pass nor
# a hard breach, so it fails with its own reason rather than being waved
# through. Nothing here accepts or records a justification — accepting one is a
# decision, and §13 says none is built.
JUSTIFIED_MAX_MONTHS: dict[str, int] = {
    "Working Capital Amortising": 60,
}

# Two parts of the bank's answer are deliberately not encoded. "Annually
# renewable" describes a renewal event, not a bound on the tenor a form carries,
# and a facility's 1–3 year grace period needs a field the schema does not have.
# Either one would be a term the applicant never entered.


def check_tenor(case: CreditCase) -> Evidence:
    """V-03 against the maximum tenor for its purpose — TBD-E03."""
    purpose = case.application.purpose
    months = case.application.tenor_months
    cap = TENOR_MAX_MONTHS[purpose]

    if months <= cap:
        return Evidence(
            name="tenor_max",
            status="pass",
            detail=f"{months} months, within the {cap}-month cap for {purpose}",
        )

    justified = JUSTIFIED_MAX_MONTHS.get(purpose)
    if justified is None:
        return Evidence(
            name="tenor_max",
            status="fail",
            detail=f"{months} months exceeds the {cap}-month cap for {purpose}",
        )
    if months <= justified:
        return Evidence(
            name="tenor_max",
            status="fail",
            detail=f"{months} months exceeds {cap} for {purpose}; allowed to "
            f"{justified} only with written justification",
        )
    return Evidence(
        name="tenor_max",
        status="fail",
        detail=f"{months} months exceeds the {justified}-month ceiling for "
        f"{purpose}, which no justification lifts",
    )


# How a tier is reported. `warn` is not a softened failure: the bank permits a
# watch-list sector, and the reduced advance rate is the condition, not a
# decline. Applying that reduction would change the recognition ratio
# (담보인정비율, V-26), which is a decision — §13 — so it is named and not made.
TIER_STATUS: dict[str, str] = {
    "restricted": "fail",
    "watch": "warn",
    "clear": "pass",
}


def screen_industry(
    case: CreditCase, config: dict | None = None
) -> tuple[Evidence, IndustryScreen | None]:
    """The applicant's industry (업종) against the bank's restricted and watch lists.

    Returns the finding and the judgement behind it. The judgement is returned
    separately rather than folded into the `Evidence` because
    `confidence.industry_confidence` needs the quote to check it, and a caller
    that only prints findings should not have to parse one back out of prose.
    """
    purpose = (case.corp.business_purpose or "").strip()

    # No text, no call. Screening on a company name and a registered industry
    # code (업종코드) alone would be a judgement with nothing behind it — and it
    # would bill for one. A filing that states no business purpose is a fact
    # about the filing, so it is reported as one.
    if not purpose:
        return (
            Evidence(
                name="industry",
                status="skip",
                detail="the filing states no business purpose (사업목적), and a "
                f"registered industry code (업종코드) {case.corp.industry_code} alone"
            ),
            None,
        )

    config = config or load_config(INDUSTRY_CONFIG_PATH)
    payload = {
        "corp_name": case.corp.corp_name,
        "industry_code": case.corp.industry_code,
        "business_purpose": purpose,
    }

    # `cache_key` names its first argument `file_hash`; the screen's input is not
    # a file, so it gets a hash of the exact text the model is shown. Same
    # contract either way — change any of it and the entry no longer answers.
    input_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    prompt_text = json.dumps(config["templates"], sort_keys=True, ensure_ascii=False)
    key = cache_key(
        input_hash, config["model"]["identifier"], prompt_text, IndustryScreen
    )

    cached = cache_read(INDUSTRY_CACHE_DIR, key)
    if cached is not None:
        screen = IndustryScreen.model_validate(cached)
    else:
        chain = build_chain(config, IndustryScreen)
        screen = chain.invoke(payload)
        cache_write(INDUSTRY_CACHE_DIR, key, screen.model_dump(mode="json"))

    return _finding(screen, case), screen


def _finding(screen: IndustryScreen, case: CreditCase) -> Evidence:
    """One tier as the `Evidence` the rest of the pipeline already reads."""
    if screen.tier == "clear":
        detail = (
            f"neither list matched — read {screen.source}: {screen.rationale}"
        )
    else:
        # The source is in the detail because the two inputs disagree and the
        # disagreement is the finding: a reader seeing "watch" needs to know
        # whether it came from the company's own words or from a code registered
        # decades ago. Naming the code either way makes that visible without a
        # second lookup.
        decided = (
            "the filing's own words"
            if screen.source == "business_purpose"
            else "the registered industry code (업종코드)"
        )
        detail = (
            f"{screen.tier}: {screen.category} — decided on {decided} "
            f"(업종코드 {case.corp.industry_code}), quoting "
            f"{screen.evidence.strip()!r}"
        )
        # The finding names the condition, not what to do about it. That the
        # reduction is reported and never applied is recorded on `TIER_STATUS`
        # above and in PROJECT_SPEC §13, deliberately not here — a per-case line
        # is the wrong place to restate a standing design decision.
        if screen.tier == "watch":
            detail += "; permitted with elevated review and a reduced advance rate"

    return Evidence(name="industry", status=TIER_STATUS[screen.tier], detail=detail)


def check_case(
    case: CreditCase, config: dict | None = None
) -> tuple[list[Evidence], IndustryScreen | None]:
    """Every intake check over one case, and the one judgement among them.

    The findings are a list so a third check can be added without changing what
    callers read. The screen rides alongside rather than inside it because V-30
    has to re-read its quote to score it, and reparsing that back out of a
    finding's prose would make the check depend on how the prose is worded.
    None when no screen ran.

    Bills on a cache miss — see the module docstring.
    """
    industry, screen = screen_industry(case, config)
    return [check_tenor(case), industry], screen
