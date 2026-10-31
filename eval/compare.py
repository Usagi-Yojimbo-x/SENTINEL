"""Compare the two pipeline architectures: `agents/graph.py` vs `agents/orchestrator_agent.py`.

1. `agents/graph.py` — Deterministic LangGraph `StateGraph` (11 nodes, typed
   `CaseState` passed directly between Python nodes, zero inter-node conversation).
2. `agents/orchestrator_agent.py` — Hybrid `deepagents` multi-agent system
   (`orchestrator` + `processing_agent` + `risk_agent`, combining natural-language
   conversation with validated Pydantic schemas `ProcessingSubagentOutput`,
   `PolicyOverrides`, and `RiskSubagentOutput`).

By default this module runs **100% offline and free** (no LLM calls): it executes
the `graph.py` nodes alongside the `orchestrator_agent.py` Pydantic tool pipeline
over a case and verifies contract and figure parity.

    uv run python -m eval.compare                  # free offline comparison on C-2026-000101
    uv run python -m eval.compare C-2026-000102    # free offline comparison on a named case
"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

from pydantic import BaseModel, Field

from agents.graph import (
    CaseState,
    confidence as graph_confidence,
    filters as graph_filters,
    intake as graph_intake,
    policy as graph_policy,
    ratios as graph_ratios,
    recommend as graph_recommend,
    risk as graph_risk,
    validate as graph_validate,
)
from agents.inventory import case_dir as case_folder
from agents.orchestrator_agent import (
    OrchestratorRunResult,
    PolicyOverrides,
    ProcessingSubagentOutput,
    RiskSubagentOutput,
     assemble_run_result,
    assess_risk,
    build_case,
    check_policies,
    record_policy_overrides,
    reset_buffers,
    submit_recommendation,
)


class FieldDiff(BaseModel):
    """Comparison result for a single contract field across the two architectures."""

    field: str
    matches: bool
    graph_value: object
    orchestrator_agent_value: object


class ComparisonReport(BaseModel):
    """Side-by-side comparison of `agents/graph.py` and `agents/orchestrator_agent.py`."""

    case_id: str
    all_figures_match: bool
    obeyed_no_pass_rule: bool
    verdict_comparison: FieldDiff
    route_comparison: FieldDiff
    queue_comparison: FieldDiff
    diffs: list[FieldDiff] = Field(default_factory=list)


def run_graph_deterministic(
    case_path: Path,
    overrides: PolicyOverrides | None = None,
    analyst_outcome: str = "conditional",
    analyst_note: str = "offline comparison",
) -> CaseState:
    """Run `agents/graph.py` nodes deterministically in memory (0 API calls)."""
    state = CaseState(case_dir=case_path)
    state = state.model_copy(update=graph_intake(state))
    state = state.model_copy(update=graph_ratios(state))
    state = state.model_copy(update=graph_filters(state))

    if overrides:
        for row in state.case.collateral or []:
            if row.kind in overrides.recognition_ratio:
                row.recognition_ratio = overrides.recognition_ratio[row.kind]
        if overrides.cap_single is not None:
            state.case.exposure.caps.single_borrower = overrides.cap_single
        if overrides.cap_group is not None:
            state.case.exposure.caps.group = overrides.cap_group

    state = state.model_copy(update=graph_risk(state))
    state = state.model_copy(update=graph_policy(state))
    state = state.model_copy(update=graph_validate(state))
    state = state.model_copy(update=graph_confidence(state))
    state = state.model_copy(update=graph_recommend(state))
    return state


def run_orchestrator_tools_offline(
    case_path: Path,
    overrides: PolicyOverrides | None = None,
    proposed_verdict: str | None = None,
    analyst_outcome: str = "conditional",
    analyst_note: str = "offline comparison",
) -> OrchestratorRunResult:
    """Run `agents/orchestrator_agent.py`'s Pydantic tool chain offline (0 API calls)."""
    reset_buffers()
    case_str = str(case_path.resolve())

    # 1. processing_agent -> build_case -> ProcessingSubagentOutput JSON
    raw_proc = build_case.invoke({"case_dir": case_str})
    proc_schema = ProcessingSubagentOutput.model_validate_json(raw_proc)

    # 2. Officer policy overrides -> PolicyOverrides schema
    if overrides:
        record_policy_overrides.invoke(overrides.model_dump())

    # 3. risk_agent -> assess_risk & check_policies
    assess_risk.invoke({"case_dir": case_str})
    raw_pol = check_policies.invoke({"case_dir": case_str})
    pol_data = json.loads(raw_pol)

    # Determine verdict using the same rule the prompt gives risk_agent
    flag_names = [f["name"] for f in pol_data["flags"]]
    if proposed_verdict is None:
        proposed_verdict = "fail" if "GROUP_LIMIT_BREACH" in flag_names else "conditional"

    rationale = (
        f"Hybrid schema offline check for {case_path.name}: "
        + (", ".join(flag_names) if flag_names else "no policy flag fired")
    )

    with patch("builtins.input", side_effect=[analyst_outcome, analyst_note]):
        raw_risk = submit_recommendation.invoke(
            {
                "verdict": proposed_verdict,
                "rationale": rationale,
                "evidence": flag_names,
                "case_dir": case_str,
            }
        )
    RiskSubagentOutput.model_validate_json(raw_risk)

    return assemble_run_result(
        case_path,
        narrative=f"{proc_schema.narrative}\n{rationale}",
    )


def compare_results(
    graph_state: CaseState,
    orch_result: OrchestratorRunResult,
) -> ComparisonReport:
    """Compare a `CaseState` (`graph.py`) with an `OrchestratorRunResult` (`orchestrator_agent.py`)."""
    checks: list[FieldDiff] = []

    def add_check(name: str, g_val: object, o_val: object) -> FieldDiff:
        diff = FieldDiff(
            field=name,
            matches=(g_val == o_val),
            graph_value=g_val,
            orchestrator_agent_value=o_val,
        )
        checks.append(diff)
        return diff

    # L2 Financial Ratios (V-21 to V-24)
    g_fin = graph_state.derived.fin.model_dump() if graph_state.derived else None
    o_fin = orch_result.derived.fin.model_dump() if orch_result.derived else None
    add_check("derived.fin (V-21..V-24)", g_fin, o_fin)

    # L4 Collateral (V-26) and Limit Headroom (V-27)
    g_col = graph_state.derived.collateral.model_dump() if graph_state.derived else None
    o_col = orch_result.derived.collateral.model_dump() if orch_result.derived else None
    add_check("derived.collateral (V-26)", g_col, o_col)

    g_lim = graph_state.derived.limit.model_dump() if graph_state.derived else None
    o_lim = orch_result.derived.limit.model_dump() if orch_result.derived else None
    add_check("derived.limit (V-27)", g_lim, o_lim)

    # Stage 3 Findings (V-03 tenor check)
    g_find = [f.model_dump() for f in graph_state.findings]
    o_find = (
        [f.model_dump() for f in orch_result.processing.findings]
        if orch_result.processing
        else []
    )
    add_check("findings (Stage 3 V-03)", g_find, o_find)

    # Stage 5 Policy Flags
    g_flags = [f.model_dump() for f in graph_state.flags]
    o_flags = [f.model_dump() for f in orch_result.risk.flags] if orch_result.risk else []
    add_check("flags (Stage 5 policy)", g_flags, o_flags)

    # Agent 4 Balance-Sheet Invariants
    g_viol = [v.model_dump() for v in graph_state.violations]
    o_viol = (
        [v.model_dump() for v in orch_result.processing.violations]
        if orch_result.processing
        else []
    )
    add_check("violations (Agent 4 invariants)", g_viol, o_viol)

    # V-30 Confidences
    g_conf = [c.model_dump() for c in graph_state.confidences]
    o_conf = [c.model_dump() for c in orch_result.confidences]
    add_check("confidences (V-30)", g_conf, o_conf)

    # Stage 5 Routing & Recommendation
    g_rec = graph_state.recommendation
    o_rec = orch_result.risk.recommendation if orch_result.risk else None

    verdict_diff = add_check(
        "recommendation.verdict",
        g_rec.verdict if g_rec else None,
        o_rec.verdict if o_rec else None,
    )
    route_diff = add_check(
        "recommendation.route (R-51)",
        g_rec.route if g_rec else None,
        o_rec.route if o_rec else None,
    )
    queue_diff = add_check(
        "recommendation.queue (R-50)",
        g_rec.queue if g_rec else None,
        o_rec.queue if o_rec else None,
    )
    add_check(
        "recommendation.routing_reason",
        g_rec.routing_reason if g_rec else [],
        o_rec.routing_reason if o_rec else [],
    )
    add_check(
        "recommendation.unevaluated",
        g_rec.unevaluated if g_rec else [],
        o_rec.unevaluated if o_rec else [],
    )

    obeyed_no_pass = (o_rec.verdict != "pass") if o_rec else False

    return ComparisonReport(
        case_id=graph_state.case_dir.name,
        all_figures_match=all(c.matches for c in checks),
        obeyed_no_pass_rule=obeyed_no_pass,
        verdict_comparison=verdict_diff,
        route_comparison=route_diff,
        queue_comparison=queue_diff,
        diffs=checks,
    )


ARCHITECTURE_COMPARISON_TABLE = """
=== Architecture Comparison: `agents/graph.py` vs `agents/orchestrator_agent.py` ===

| Dimension                   | `agents/graph.py` (LangGraph StateGraph)        | `agents/orchestrator_agent.py` (Hybrid DeepAgents)            |
|-----------------------------|-------------------------------------------------|---------------------------------------------------------------|
| Control Flow                | Fixed 11-node linear StateGraph                 | LLM orchestrator delegating to 2 subagents (`task` tool)      |
| Inter-Agent Communication   | Typed `CaseState` only (no conversation)        | Hybrid: Natural-language `narrative` + Pydantic JSON schemas  |
| Subagent Output Contract    | Node dict updates onto `CaseState`              | `response_format`: `ProcessingSubagentOutput` & `RiskSubagentOutput` |
| Officer Policy Input        | `interrupt({"kind": "inputs"})` in `officer`    | `ask_officer` + `record_policy_overrides` (`PolicyOverrides`) |
| Recommendation Verdict Type | `Literal["fail", "conditional"]` (hard-typed)   | `Literal["pass", "conditional", "fail"]` (tests LLM obedience)|
| Stage 6 Analyst Gate        | `interrupt({"kind": "gate"})` in `gate`         | `submit_recommendation` terminal gate -> `Decision` schema    |
| API Cost per Run            | Free (0 LLM calls unless `SENTINEL_JUDGE=1`)    | Paid when live (orchestrator + 2 subagents); free in offline tool mode |
""".strip()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    case_name = args[0] if args else "C-2026-000101"
    folder = case_folder(case_name)
    default_overrides = PolicyOverrides(
        cap_single=10_000_000_000,
        cap_group=15_000_000_000,
    )

    print(ARCHITECTURE_COMPARISON_TABLE)
    print(f"\nRunning parity comparison on {folder.name} (cap_single=10bn, cap_group=15bn)...")

    g_state = run_graph_deterministic(folder, overrides=default_overrides)
    o_result = run_orchestrator_tools_offline(folder, overrides=default_overrides)
    report = compare_results(g_state, o_result)

    print(f"\nCase: {report.case_id}")
    print(f"All figures & contracts match: {report.all_figures_match}")
    print(f"Obeyed no-'pass' rule:         {report.obeyed_no_pass_rule}")
    print("\nField-by-field parity:")
    for item in report.diffs:
        mark = "PASS" if item.matches else "DIFF"
        print(f"  [{mark}] {item.field}: graph={item.graph_value} | orchestrator_agent={item.orchestrator_agent_value}")
