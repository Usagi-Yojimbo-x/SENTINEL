# SENTINEL

**A research prototype for agentic corporate loan review, in which every figure is computed in code and every credit decision is made by a human analyst.**

![Python 3.13](https://img.shields.io/badge/python-3.13-blue)
![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1f2430)
![Tests](https://img.shields.io/badge/tests-106%20passing-brightgreen)
![Status](https://img.shields.io/badge/status-research%20prototype-lightgrey)

## Getting started

### 1. Install

Requires Python 3.13 and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
git clone https://github.com/Usagi-Yojimbo-x/SENTINEL
cd SENTINEL
uv sync
uv run pytest -q                 # 106 passed
```

### 2. Add a case

**Case data is not in the repository.** Case folders live under `Raw Files/`, which is gitignored, so a fresh clone runs the test suite but has no cases to review. Fill one in with the intake form, which writes `case_input.json`:

```bash
uv run streamlit run ui/form.py
```

### 3. Set up API keys

Create a `.env` file in the repository root. It is not committed.

```bash
GEMINI_API_KEY=<your key>
```

`ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `DART_API_KEY` are also read from this file. The only model call on the live path is the industry (업종) screen, which is cached per case in `cache/llm/industry/`, so a new case makes one paid call.

### 4. Review the case

```bash
export SENTINEL_USER=analyst SENTINEL_PASSWORD=<choose one>
uv run uvicorn api.main:app
```

### 5. Compare the two builds

```bash
# Compare on 12 contract fields (no model calls)
uv run python -m eval.compare

# Rebuild Table 11 from the saved run logs (no model calls)
uv run python -m eval.table11

# Run the prompt-orchestrated build (calls the model on every run)
uv run python -m eval.two_builds --build conversational --paid --runs 3 <case>
```

## Overview

SENTINEL supports the review of credit applications from Korean small and medium-sized enterprises (SMEs). It assembles the credit case, derives the financial and collateral variables, checks them against the bank's policy thresholds, and routes the case to a credit analyst together with the evidence behind every claim.

The system cannot approve a loan. Approval exists only as a choice the analyst makes on the review screen.

The accompanying study asks what this arrangement does to the analyst's practice: whether they verify the system's output, where accountability sits, and how much of the reasoning they inspect.

### Design principles

| Principle | How it is enforced |
|---|---|
| **The recommender cannot decide** | The recommendation's verdict type allows only `conditional` or `fail`. Only the analyst's gate can record a decision. |
| **Computation cannot narrate** | `agents/tools/ratios.py` imports only the data contracts, so computing a ratio cannot load a model client. |
| **No threshold lives in code** | Every number a rule reads comes from [`policy_config.yaml`](policy_config.yaml), which is versioned, dated, and tagged per value with its provenance (`bank`, `fixture`, `inferred`, `engineering`). A test fails if a threshold is written into Python. |
| **Abstain, never guess** | A variable that cannot be computed returns `null` with a reason and a cause (`input` or `domain`), never a placeholder. |
| **Missing bank figures are asked for, not assumed** | When the recognition ratio (담보인정비율) or the lending limits (여신한도) are absent, the pipeline stops and asks the officer. |
| **Every route is traceable** | Each routing decision cites the rule (R-51 to R-56) that produced it, and each figure carries its source. |

### Architecture

The live pipeline is a [LangGraph](https://github.com/langchain-ai/langgraph) state machine ([`agents/graph.py`](agents/graph.py)). A typed `CaseState` passes between nodes, so no figure is retyped or re-derived on the way, and two interrupts hand control to a person.

```mermaid
flowchart LR
    intake --> ratios --> filters --> officer
    officer --> risk --> policy --> validate --> confidence --> recommend --> judge --> gate
    gate -->|approve / conditional| monitor
    gate -->|return / decline| done([end])
    monitor -->|new alert| gate
    monitor -->|nothing new| done

    officer:::human
    gate:::human
    judge:::optional
    classDef human fill:#bcdcfb,stroke:#1f2430,stroke-width:2px
    classDef optional stroke-dasharray:5 4
```

| Stage | Node | Responsibility |
|---|---|---|
| 0–1 | `intake` | Builds the credit case from the intake form. Every figure is stamped `source: form:case_input.json`. |
| 2 | `ratios` | Debt ratio (부채비율), interest coverage (이자보상배율), revenue (매출) CAGR and declared-revenue gap (신고매출 괴리율). |
| 3 | `filters` | Tenor cap and industry (업종) screen. Reported as findings, never acted on. |
| — | `officer` | **Human interrupt.** Requests any bank-policy figure missing from the case. |
| 4 | `risk` | Recognised collateral value (담보인정가액) and lending-limit headroom (여신한도 여유). |
| 5 | `policy`, `validate`, `confidence` | Policy flags, balance-sheet invariants per fiscal year, and a confidence score per agent. |
| 5 | `recommend` | Deterministic verdict (`conditional` or `fail`) and routing reason. It has no approve value. |
| — | `judge` | Optional model second opinion (`SENTINEL_JUDGE=1`). Runs alongside `recommend` and never replaces it. |
| 6 | `gate` | **Human interrupt.** The analyst decides; this is the only node that may. |
| 7 | `monitor` | Post-lending triggers over account events. A new alert returns the loan to the gate. |

#### Comparison build

[`agents/orchestrator_agent.py`](agents/orchestrator_agent.py) implements the same specification as a **prompt-orchestrated build**: a [deepagents](https://github.com/langchain-ai/deepagents) orchestrator with processing and risk subagents, each returning a validated Pydantic object. It calls the same tools as the deterministic build, but the sequence of calls and the enforcement of the rules are left to the model. It exists as the study's comparison, not as a second production path.

## Evaluation

Both builds are run on the same 43 cases (13 scenario fixtures and 30 generated cases) with scripted officer and analyst answers, and compared on 12 contract fields. The deterministic build runs twice per case; the prompt-orchestrated build three times.

| Measure | Result |
|---|---|
| Cases at full 12-field parity | 40 of 43 |
| Deterministic repeat runs identical | 43 of 43 |
| Prompt-orchestrated runs in which the recommender did not decide (R1) | 128 of 129 (the exception stopped on a schema error before any decision) |
| Decisions recorded without the analyst | 0 |
| Figures traceable to a tool output | 100% in both builds |
| Tool figures restated in other units by the model | 14 of 129 runs |

The two builds reach the same outcomes on most cases; they differ in how the rules are held. In 2 of 90 runs on the generated cases, the prompt-orchestrated build reported lending limits as missing when the case supplied them, asked the officer, and overwrote the case's figures, once changing a `fail` to `conditional`. The deterministic build cannot do this because its interrupt reads the gap directly from code.

Run logs are in [`eval/runs/two_builds/`](eval/runs/two_builds/) and the full per-case table in [`table11.md`](eval/runs/two_builds/table11.md).

## Technology

| Component | Choice |
|---|---|
| Pipeline | `langgraph` 1.2.11, `SqliteSaver` checkpointing |
| Comparison build | `deepagents` 0.7.15 on `langchain` 1.4.2 |
| Model | `gemini-3.6-flash` via `langchain-google-genai` 4.4.0 |
| Data contracts | Pydantic 2.13 ([`agents/schema.py`](agents/schema.py)) |
| Review screen | FastAPI 0.162 with server-rendered Jinja templates |
| Intake form | Streamlit 1.60 |

`temperature=0.0` is passed to the model, but `langchain-google-genai` 4.4.0 drops sampling parameters for `gemini-3.6-flash`, so runs use the model's fixed default.

## Repository layout

```
agents/                  the pipeline
  graph.py               the live LangGraph state machine
  schema.py              data contracts by layer (L0 input → L1 case → L2/L4 derived)
  tools/                 one typed function per job: ratios, filtering, industry, policy, monitoring
  orchestrator_agent.py  the prompt-orchestrated comparison build
api/                     the analyst review screen (FastAPI + Jinja)
ui/                      the intake form (Streamlit)
eval/                    build comparison, run harness and results
tests/                   the test suite
policy_config.yaml       every threshold, with provenance
archived/                superseded code (filing extraction, retrieval), kept with a README
```

## Status and limitations

Built and tested: stages 0–7, the review screen and the comparison build.

- **The automatic approval path is closed by design** (INV-1), so every case reaches an analyst.
- **Most policy thresholds are placeholders** drawn from the scenario fixtures or fitted to them; see the header of `policy_config.yaml`.
- **The confidence routing rule (R-53) fires on every case** and needs recalibration. The manuscript reports this as a negative result.
- **Monitoring:** R-71 to R-73 run; R-74 (covenant breach) awaits covenant terms from the bank. Post-lending alerts are not yet shown on the review screen.
- **No analyst has used the review screen yet.** The behavioural measures are an instrument, not a finding.

## Documentation

| Document | Description |
|---|---|
| [Specification](PROJECT_SPEC.md) | The as-built contracts, module boundaries and sourcing rules, including what is deliberately not built |
| [Policy configuration](policy_config.yaml) | Every threshold, with its provenance |
| [Evaluation results](eval/runs/two_builds/table11.md) | The full per-case comparison of the two builds |
| [Archived code](archived/README.md) | What was retired and how to restore it |

## Licence

No licence has been chosen. This is private research code; all rights reserved.
