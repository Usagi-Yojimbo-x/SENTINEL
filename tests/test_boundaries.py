"""R2 module-boundary tests: arithmetic and confidence modules cannot reach a model.

Runs in a fresh Python subprocess so earlier tests in the same pytest session
cannot mask or falsely trigger `sys.modules` checks.
"""

import subprocess
import sys

FORBIDDEN_MODULES = (
    "agents.processing_agent",
    "pdfplumber",
    "langchain",
    "langchain_core",
    "langchain_google_genai",
    "deepagents",
    "langgraph",
)


def _imported_forbidden(target_modules: tuple[str, ...]) -> list[str]:
    code = (
        "import json, sys; "
        + "; ".join(f"import {m}" for m in target_modules)
        + f"; bad = [m for m in {FORBIDDEN_MODULES!r} if m in sys.modules]"
        + "; print(json.dumps(bad))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    import json

    return json.loads(proc.stdout.strip())


def test_ratios_and_risk_agent_import_no_model_or_filing_stack():
    """R2: computing ratios or risk metrics must never load an LLM or filing library."""
    leaked = _imported_forbidden(("agents.tools.ratios", "agents.risk_agent"))
    assert leaked == [], f"R2 module boundary crossed; leaked: {', '.join(leaked)}"


def test_confidence_module_imports_no_model_or_filing_stack():
    """Confidence scoring reads finished contracts only and stays model-free."""
    leaked = _imported_forbidden(("agents.confidence",))
    assert leaked == [], f"Confidence module leaked forbidden imports: {', '.join(leaked)}"
