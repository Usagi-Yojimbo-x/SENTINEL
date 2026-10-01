"""Stage 3 — the industry (업종) screen. A judgement, and the one that bills.

The bank's restricted and watch lists are the one policy here that a table
cannot hold. Most of what they name is not a sector: "unlicensed" lending is a
licence, "speculative" acquisition an intent, and a sanctioned entity an
identity — none of the three is a KSIC code, and a keyword list for them would
either miss every case or fire on every licensed lender. So the lists live in a
prompt (`agents/industry_config.yml`) and a model reads them.

**This tool calls a model and bills on a cache miss**, once per case. Its answers
are cached on the same terms as every other paid response, under their own
schema and their own directory, so they can never collide with or invalidate the
twelve extractions in `cache/llm/parsed`.

"""

import hashlib
import json
from pathlib import Path

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.prompts import ChatPromptTemplate

from ..confidence import Evidence
from ..schema import CreditCase, IndustryScreen
from ..utils import cache_key, cache_read, cache_write, load_config

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
INDUSTRY_CONFIG_PATH = HERE.parent / "industry_config.yml"

# Its own directory, not cache/llm/parsed. Nothing here is regenerable for free.
INDUSTRY_CACHE_DIR = REPO_ROOT / "cache" / "llm" / "industry"


load_dotenv()


def _chain(config: dict):
    """Prompt | model, structured into `IndustryScreen`.

    Mustache, and the user template uses triple braces: double braces
    HTML-escape the quotation marks a 감사보고서 prints, and the citation check
    compares against the unescaped source.
    """
    llm = init_chat_model(
        model=config["model"]["identifier"],
        model_provider=config["model"]["provider"],
        **config["model"].get("parameters", {}),
    )
    prompt = ChatPromptTemplate.from_messages(
        [(t["role"], t["content"]) for t in config["templates"]],
        template_format="mustache",
    )
    return prompt | llm.with_structured_output(IndustryScreen)


# `warn` is not a softened failure: the bank permits a watch-list sector. The
# reduced advance rate is reported, never applied (§13).
TIER_STATUS: dict[str, str] = {
    "restricted": "fail",
    "watch": "warn",
    "clear": "pass",
}


def screen_industry(
    case: CreditCase, config: dict | None = None
) -> tuple[Evidence, IndustryScreen | None]:
    """The applicant's industry (업종) against the bank's restricted and watch lists.

    Returns the finding and the judgement behind it — V-30 needs the quote to
    check it.
    """
    purpose = (case.corp.business_purpose or "").strip()

    # No text, no call: a screen on the code alone would be a judgement with
    # nothing behind it, and it would bill for one.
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

    # `cache_key`'s first argument is named `file_hash`; this input is not a
    # file, so it gets a hash of the exact text the model is shown.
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
        chain = _chain(config)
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
        # Which input decided is part of the finding: the code and the filing
        # disagree, and 68211 vs 부동산개발 is the fact an analyst acts on.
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
        # The condition, not what to do about it — see `TIER_STATUS`.
        if screen.tier == "watch":
            detail += "; permitted with elevated review and a reduced advance rate"

    return Evidence(name="industry", status=TIER_STATUS[screen.tier], detail=detail)
