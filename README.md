# SENTINEL

A research prototype for agentic corporate loan review. Every figure is computed in code, and every decision is left to a human credit analyst.

SENTINEL assembles a Korean SME's credit case, derives the financial and collateral variables, checks them against the bank's policy thresholds, and routes the case to an analyst along with the evidence behind each claim. Nothing in the system can approve a loan. Approval exists only as a choice the analyst makes at the review screen.

The research question is what this arrangement does to the analyst's practice: whether they verify the system's output, where accountability sits, and how much of the reasoning they inspect. The manuscript is in [`docs/manuscript/`](docs/manuscript/).

## How it works

The live pipeline is a [LangGraph](https://github.com/langchain-ai/langgraph) state machine (`agents/graph.py`). A typed `CaseState` passes between nodes, so no figure is retyped or re-derived along the way.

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

| Stage | Node | What it does |
|---|---|---|
| 0–1 | `intake` | Builds the credit case from the typed form. Every figure is stamped `source: form:case_input.json`. |
| 2 | `ratios` | Debt ratio (부채비율), interest coverage (이자보상배율), revenue (매출) CAGR, declared-revenue gap (신고매출 괴리율). |
| 3 | `filters` | Tenor cap. Reported, never acted on. |
| — | `officer` | **Stops for a person** when the bank's own figures are missing: the recognition ratio (담보인정비율) and the lending-limit caps (여신한도). |
| 4 | `risk` | Recognised collateral value (담보인정가액) and lending-limit headroom (여신한도 여유). |
| 5 | `policy`, `validate`, `confidence` | Policy flags, balance-sheet invariants per fiscal year, and a confidence score per agent. |
| 5 | `recommend` | A deterministic verdict and routing reason. It can say `conditional` or `fail`, never approve. |
| — | `judge` | Optional model second opinion, off unless `SENTINEL_JUDGE=1`. It runs alongside `recommend` and never replaces it. |
| 6 | `gate` | **The analyst decides.** This is the only node that may. |
| 7 | `monitor` | Post-lending triggers over the account events. A new alert sends the loan back to the gate. |

![The deterministic build as three layers](docs/figures/figure3_deterministic.png)

### Design rules

- **Abstain, never guess.** A variable that cannot be computed returns null with a reason. It never returns a placeholder value.
- **No threshold lives in code.** Every number a rule reads comes from [`policy_config.yaml`](policy_config.yaml). The file is versioned and dated, and each value carries a provenance tag: `bank`, `fixture`, `inferred` or `engineering`. A test fails if one is written into Python.
- **Recommending and deciding are separate types.** The recommendation's verdict type has no approve value, so an approval can only come from the analyst.
- **The arithmetic is isolated.** `agents/tools/ratios.py` imports only the data contracts, so computing a ratio cannot load a model client.

### Two builds, one specification

`agents/orchestrator_agent.py` implements the same stages as a **prompt-orchestrated build** (multi-agent subagents on [deepagents](https://github.com/langchain-ai/deepagents)), each returning a validated Pydantic object. It is kept as the paper's comparison build, not as a second production path.

![The prompt-orchestrated comparison build](docs/figures/figure5_conversational.png)

#### Implementation stack & evaluation harness (referenced from the manuscript)

Framework and file-level details omitted from Sections Ⅳ–Ⅴ of the KMR manuscript live here:

- **Runtime & frameworks:** Python 3.13, `langgraph` 1.2.11 (deterministic state machine in `agents/graph.py` with `SqliteSaver` checkpointing in `cache/graph/cases.sqlite`), `deepagents` 0.7.15 (prompt-orchestrated comparison build in `agents/orchestrator_agent.py`), `langchain` 1.4.2, `langchain-core` 1.6.3, `langchain-google-genai` 4.4.0, `Pydantic` v2 typed contracts (`agents/schema.py`), `FastAPI` + Jinja server-rendered analyst review screen (`api/main.py`, separate behavioural event log in `cache/events/analyst.sqlite`), and `Streamlit` intake form (`ui/form.py`).
- **Model configuration:** `gemini-3.6-flash`; `temperature=0.0` is sent but `langchain-google-genai` 4.4.0 drops it for this model, so sampling is the model's fixed default (industry (업종) screen cached per case in `cache/llm/industry/`; optional second-opinion reviewer disabled unless `SENTINEL_JUDGE=1`).
- **Evaluation scripts:**
  - `eval/compare.py`: deterministic vs. prompt-orchestrated contract parity check across 12 fields (0 model calls).
  - `eval/two_builds.py`: executes both builds with scripted inputs (`eval/two_builds_answers.yaml`) and writes JSONL logs to `eval/runs/two_builds/`: `2026-11-28.jsonl` (13 scenario cases: 86 deterministic + 39 prompt-orchestrated runs) and `2026-12-01.jsonl` (30 generated cases: 90 prompt-orchestrated runs).
  - `eval/table11.py`: aggregates saved JSONL runs into `eval/runs/two_builds/table11.md` (free, reads disk only).

## Getting started

Requires Python 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest -q          # 102 passed
```

**Case data is not in the repository.** The case folders live under `Raw Files/`, which is gitignored. A fresh clone runs the test suite, but has no cases to review until some are added.

To run the analyst's review screen:

```bash
export SENTINEL_USER=analyst SENTINEL_PASSWORD=<choose one>
uv run uvicorn api.main:app
```

Model access is configured through `.env`, which is not committed. The variables it uses are `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `DART_API_KEY`. All paid responses are cached to disk. The only model call on the live path is the industry (업종) screen, and it is cached per case.

## Repository layout

```
agents/              the pipeline
  graph.py           the live LangGraph state machine
  schema.py          the data contracts, by layer (L0 typed → L1 case → L2/L4 derived)
  tools/             one typed function per job: ratios, filtering, policy, monitoring, industry
  orchestrator_agent.py   the conversational comparison build
api/                 the analyst's review screen (FastAPI + Jinja)
ui/                  the case-entry form (Streamlit)
eval/                scoring and the build comparison
tests/               the test suite
policy_config.yaml   every threshold, with provenance
docs/
  manuscript/        the paper drafts
  figures/           the figures used in the paper
  related-work/      the comparison systems, with reading notes
archived/            superseded code (filing extraction, retrieval), kept with a README
```

## Status

Built and tested: stages 0–7, the review screen, and the comparison build.

Not built, or not yet usable:

- **The automatic approval path is closed** by design (INV-1), so every case reaches an analyst.
- **Monitoring:** R-71 to R-73 run. R-74 (covenant breach) waits on the bank to define covenant terms. Post-lending alerts are not yet shown on the review screen.
- **The confidence-based routing rule (R-53)** fires on every case and needs recalibration. The manuscript reports this as a negative result.
- **No analyst has used the review screen yet.** The behavioural measures are an instrument, not a result.

## Documentation

- [`PROJECT_SPEC.md`](PROJECT_SPEC.md): the as-built specification and the list of what is deliberately not built.
- [`docs/related-work/`](docs/related-work/): the systems the manuscript compares against.

## Licence

No licence has been chosen yet. This is private research code.
