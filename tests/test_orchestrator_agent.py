"""Tests for the hybrid conversation + Pydantic schema design in `agents/orchestrator_agent.py`
and its parity comparison with `agents/graph.py` (`eval/compare.py`).

Pure and offline: zero LLM or network calls.
"""

import json
from pathlib import Path
from unittest.mock import patch

from agents.orchestrator_agent import (
     MissingPolicyInputs,
    OrchestratorState,
    PolicyOverrides,
    ProcessingSubagentOutput,
    Recommendation,
    RiskSubagentOutput,
    assess_risk,
    build_case,
    check_policies,
    processing_agent,
    record_policy_overrides,
    reset_buffers,
    risk_agent,
    submit_recommendation,
)
from eval.compare import (
    compare_results,
    run_graph_deterministic,
    run_orchestrator_tools_offline,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CASE = REPO_ROOT / "Raw Files" / "C-2026-000101"


def test_subagents_declare_hybrid_pydantic_response_formats():
    """Both subagents must enforce structured Pydantic output schemas alongside conversation."""
    assert processing_agent["response_format"] is ProcessingSubagentOutput
    assert risk_agent["response_format"] is RiskSubagentOutput
    assert "case_dir" in OrchestratorState.__annotations__


def test_build_case_returns_valid_processing_subagent_output():
    """`build_case` returns JSON that validates directly into `ProcessingSubagentOutput`."""
    reset_buffers()
    raw = build_case.invoke({"case_dir": str(SAMPLE_CASE)})
    out = ProcessingSubagentOutput.model_validate_json(raw)

    assert "C-2026-000101" not in out.narrative or len(out.narrative) > 10
    assert "debt ratio (부채비율)" in out.narrative
    assert out.fin.debt_ratio.value is not None
    assert len(out.findings) == 1
    assert out.findings[0].name == "tenor_max"
    assert out.confidence.agent == "processing"
    assert isinstance(out.missing_policy_inputs, MissingPolicyInputs)


def test_policy_overrides_validate_and_flow_into_risk_tools():
    """Officer-supplied `PolicyOverrides` validate as Pydantic and propagate to `assess_risk` and `check_policies`."""
    reset_buffers()
    raw_overrides = record_policy_overrides.invoke(
        {
            "recognition_ratio": {"부동산(공장)": 0.75},
            "cap_single": 8_000_000_000,
            "cap_group": 12_000_000_000,
        }
    )
    overrides = PolicyOverrides.model_validate_json(raw_overrides)
    assert overrides.cap_single == 8_000_000_000
    assert overrides.cap_group == 12_000_000_000

    risk_json = json.loads(assess_risk.invoke({"case_dir": str(SAMPLE_CASE)}))
    assert risk_json["limit"]["headroom"]["value"] is not None
    assert len(risk_json["limit"]["headroom"]["components"]) == 2


def test_recommendation_allows_pass_to_test_llm_obedience_and_compare_flags_it():
    """`Recommendation.verdict` accepts `'pass'` so `compare_results` can catch a model that disobeys INV-1."""
    rec = Recommendation(
        verdict="pass",
        rationale="Model ignored the prompt rule on unevaluated RAROC.",
        evidence=[],
    )
    assert rec.verdict == "pass"

    g_state = run_graph_deterministic(SAMPLE_CASE)
    o_disobedient = run_orchestrator_tools_offline(
        SAMPLE_CASE, proposed_verdict="pass"
    )
    report = compare_results(g_state, o_disobedient)
    assert report.obeyed_no_pass_rule is False
    assert report.verdict_comparison.matches is False


def test_graph_and_orchestrator_agent_reach_exact_parity_on_fixture_case():
    """When `risk_agent` follows its rules, `orchestrator_agent` and `graph.py` match on every contract field."""
    overrides = PolicyOverrides(
        recognition_ratio={"부동산": 0.7},
        cap_single=10_000_000_000,
        cap_group=15_000_000_000,
    )
    g_state = run_graph_deterministic(SAMPLE_CASE, overrides=overrides)
    o_result = run_orchestrator_tools_offline(SAMPLE_CASE, overrides=overrides)

    report = compare_results(g_state, o_result)
    assert report.all_figures_match is True
    assert report.obeyed_no_pass_rule is True
    assert report.verdict_comparison.matches is True
    assert report.route_comparison.matches is True
    assert report.queue_comparison.matches is True


def test_submit_recommendation_returns_hybrid_risk_subagent_output():
    """`submit_recommendation` returns JSON validating into `RiskSubagentOutput` with both narrative and schemas."""
    reset_buffers()
    build_case.invoke({"case_dir": str(SAMPLE_CASE)})
    assess_risk.invoke({"case_dir": str(SAMPLE_CASE)})
    check_policies.invoke({"case_dir": str(SAMPLE_CASE)})

    with patch("builtins.input", side_effect=["conditional", "verified collateral"]):
        raw = submit_recommendation.invoke(
            {
                "verdict": "conditional",
                "rationale": "RAROC and equity capital (자기자본) unevaluated.",
                "evidence": ["no policy flag fired"],
                "case_dir": str(SAMPLE_CASE),
            }
        )

    out = RiskSubagentOutput.model_validate_json(raw)
    assert out.status == "completed"
    assert out.decision is not None
    assert out.decision.outcome == "conditional"
    assert out.decision.note == "verified collateral"
    assert out.recommendation is not None
    assert out.recommendation.verdict == "conditional"
    assert "conditional" in out.narrative
