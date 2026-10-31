# AGENTS.md

Guidance for any coding agent working in this repository — Claude Code reads it
as `CLAUDE.md` (a symlink to this file), Antigravity and the Gemini CLI read
`AGENTS.md` directly. One file so the two cannot drift.

## Read first

`PROJECT_SPEC.md` is the as-built specification — contracts, module boundaries,
sourcing rules, and §13's list of what is deliberately *not* built. It is
authoritative on design intent; this file covers operating the repo.
`WORKLOG.md` (gitignored, local) holds the dated status and cost notes.

## Standing constraint: no API credit

The project runs on a spent budget. Every paid response is cached to disk and
re-read offline, and **the working assumption for any command is that it must
not re-spend.** Two consequences that shape day-to-day work here:

- **One paid path remains**: the industry (업종) screen, `cache/llm/industry/`
  (43 entries, one per case), gitignored because it quotes the filings verbatim. The cache key
  is `sha256(input hash · model id · prompt text · schema JSON)`
  (`agents/utils.py`), so **editing `agents/industry_config.yml` or a field on
  `IndustryScreen` silently invalidates every entry and the next run bills.**
  There is no version number to bump — the invalidation is the design — so treat
  edits to those two surfaces as spending decisions, not refactors.
- `cache/llm/parsed/` still holds **12 paid filing extractions**, and nothing
  reads them any more: the extraction path is in `archived/`. They are kept
  because they are the only copy and cost real money; restoring
  `archived/processing` would make them live again. Do not delete them on the
  grounds that they are unreferenced.

Everything else is free: the form and the arithmetic over it.

### Mandatory rule: Ask permission before running any paid path

**You MUST ask the user for explicit permission before executing any command or making any change that could incur API costs or cause a cache miss.** Do not run commands that reach an LLM or paid API without prior user confirmation.

Explicit user confirmation is required before:
1. **Running pipeline commands that could miss the cache**:
   - `python -m agents.processing_agent`
   - `python -m agents.orchestrator`
   - `python -m agents.graph`
   - `python -m agents.orchestrator_agent`
   - `python -m agents.chat`
   - `python -m eval.corpus` (if executing paid LLM steps)
   - Any execution on a new or modified case folder whose industry screen is not already cached in `cache/llm/industry/`.
2. **Editing cache-key surfaces**:
   - `agents/industry_config.yml`
   - `IndustryScreen` fields or schema definitions in `agents/schema.py`
   Editing these invalidates all 15 cached industry screens and causes subsequent runs to bill. Always ask before modifying them.
3. **Restoring or invoking archived extraction paths**:
   - Any code under `archived/` that touches filing extraction or embeddings (e.g., `archived/processing`, `archived/retrieval.py`).
4. **Any direct model or external paid API calls**:
   - Any script, test, or tool invocation that makes live network calls to Gemini, Anthropic, OpenAI, or paid DART endpoints.

When requesting permission, state clearly:
- The command or file modification planned.
- The reason it is needed.
- Which API/model will be called and whether it risks a cache miss.

## Commands

`agents/` uses relative imports, so `-m` is required — a plain file path puts
`agents/` on `sys.path` instead of the repo root.

```bash
# Free — no model call. Use these to inspect the pipeline.
uv run streamlit run ui/form.py          # fill in a case, writes case_input.json
uv run python -m eval.score              # balance-sheet invariants over eval/runs
uv run python -m eval.compare            # the two builds, 12 contract fields, 0 model calls
uv run uvicorn api.main:app              # the analyst's review screen (needs SENTINEL_USER)

# Bills only on a cache miss; currently all hits.
uv run python -m agents.processing_agent # form + filing -> CreditCase
uv run python -m agents.orchestrator     # every stage: processing + risk + V-30
```

Tests:

```bash
uv run pytest -q
uv run pytest -q tests/test_utils.py::test_no_row_is_dropped   # single test
```

**Expected baseline is `102 passed`** — green, with nothing skipped and nothing
xfailed. `pyproject.toml` sets `testpaths = ["tests"]`, so `archived/` is not
collected: it carries its own suite, including the known `table_to_md`
continuation-table bug and two `xfail(strict=True)` markers, for code nothing on
the live path imports. Run it deliberately with
`uv run pytest -q archived/test_pdf_tools.py`.

`ruff` 0.12.0 is available (`uv run ruff check .`) but the project has no ruff
config and no lint gate.

## Architecture

Four contract levels, fenced off by banner comment in `agents/schema.py`,
because the distinction is the point — what a person typed, what a filing said,
what arithmetic concluded, and what another model decided are four different
kinds of claim:

```
L0  CaseInput   ui/form.py -> Raw Files/CaseN/case_input.json
L1  CreditCase  process()   — populated or explicitly None, never "skipped"
L2  Derived.fin        derive_fin() — nothing in it was collected
L4  Derived.collateral V-26, reads an L0 appraisal × a bank policy ratio
L4  Derived.limit      V-27, reads L0 caps − exposure − the request
V-30 confidence.py   per-agent, computed from the finished contracts
```

**`agents/` holds only what the live pipeline reaches.** Anything parked or
superseded is under `archived/` with a README saying why; nothing in `agents/`
imports it.

**Three things are agents; everything else is a tool.** The split follows the
bank's stage model (`context_docs/stages.md`), not the contract layers:

```
processing_agent  stages 0–3  builds CreditCase, derives L2, runs the filters
risk_agent        stages 4–5  V-26, V-27, and stage 5's policy flags
orchestrator      composes the stages, assembles Derived, enforces INV-3

tools/ratios.py     the arithmetic behind stages 2 and 4
tools/filtering.py  stage 3's tenor cap — free, deterministic
tools/industry.py   stage 3's 업종 screen — a judgement, and it bills
tools/policy.py     stage 5's thresholds, all read from policy_config.yaml
tools/monitoring.py stage 7's R-70 triggers over account_events.json — free
```

A tool is a plain typed function: one job, no orchestration inside, contracts in
and out. In `agents/` proper none is a LangChain `@tool`, and that is deliberate:
wrapping them would make the agents model-driven loops and bill on runs that are
free today. The `@tool` wrappers live only in `orchestrator_agent.py`, which is
the comparison build.

**Three modules have confusable names. They are not the same thing:**

```
graph.py            the live pipeline. LangGraph StateGraph, 11 nodes, typed
                    CaseState on every edge, two interrupt()s (officer, gate).
                    What api/ serves and what the manuscript's Figure 1 draws.
orchestrator.py     the plain stage composer. No graph, no agents. The only
                    module that knows every stage exists; enforces INV-3.
orchestrator_agent.py  the comparison build. deepagents create_deep_agent with
                    processing_agent and risk_agent as conversational subagents.
                    Not on the live path. Do not delete it — eval/compare.py and
                    tests/test_orchestrator_agent.py are the paper's A/B.
```

`api/` serves `graph.py` over HTTP: `main.py` (the queue and the review screen),
`events.py` (the five event kinds the record is built from), `money.py`, and
three Jinja templates. It imports `GRAPH` directly, so the screen and the
pipeline cannot drift.

**The one structural rule:** `agents/tools/ratios.py` imports only contracts.
Computing a ratio must never load LangChain, pdfplumber, or the DART client, so
`risk_agent` — which imports nothing else — stays cheap too, and neither agent
can reach the other through the arithmetic they share. `orchestrator.py` is the
only module that knows every stage exists. Check it:

```bash
uv run python -c "
import sys, agents.tools.ratios, agents.risk_agent
bad=[m for m in ('agents.processing_agent','pdfplumber','langchain') if m in sys.modules]
print('leaked:', ', '.join(bad) or 'none')"
```

### Where each number comes from

**Everything is typed.** One source now, which is the whole point of the lean
layout — and the reason `_from_form` matters more than it used to:

| source | supplies | cost |
|---|---|---|
| the form | the entire case: application, bureau, 납세, 감정평가액 + 선순위채권, 계열 여신, 과세표준, 보증서, and `no_filing`'s corp detail, statements and 기존 여신 | free |
| `no_filing.business_purpose` + 업종코드, model | the industry (업종) screen's tier | **paid** |

Reading a company from DART 기업개황 and its statements from a filing's ACODE
tags is in `archived/`. Nothing on the live path opens a document, so no figure
can claim a page number it did not come from — `_from_form` stamps every
`LineItem` `source: form:case_input.json`, and there is no longer any other
stamp it could carry.

### Gotchas that cost time

- **`RATIOS` / `ratios()` above the `# --- L2 derived variables ---` banner are
  not leftovers.** They look like the legacy system that used to share this file,
  but V-21's `debt_ratio` delegates to them so the non-positive-denominator guard
  lives in exactly one place. The walk that used them over `eval/runs/` is in
  `archived/legacy_ratios.py`; the formula table stayed.
- **Never read `LineItem.value` directly**, even though every unit is now 원.
  `_from_form` is the only writer left and it always stamps 원, so the mixed
  원/천원/만원/백만원 that made this rule necessary cannot currently occur — but
  V-23 and V-24 still span fiscal years, `normalize` is still the only accepted
  vocabulary, and the moment a filing reader comes back the guarantee is gone.
  Reading `.value` directly is a habit that would be wrong again silently.
- **`vat_gap` (V-24) is a `DerivedSeries`, not a `DerivedValue`** — its `value`
  is a `dict[fy, float]`. Formatting it like a scalar raises `TypeError`, so any
  loop over `DerivedFin` members must branch on the type.
- **`Derived` has one sub-model per layer** — `fin` (L2), `collateral` and
  `limit` (both L4).
  `orchestrator.py` iterates `Derived.model_fields` rather than naming them,
  because it previously read `derived.fin` alone and a new sub-model printed
  **nothing, silently**. Keep it iterating.
- **`recognition_ratio` and `exposure.caps` are bank policy, not applicant
  input.** They ride on `case_input.json` like everything else on the form, but
  carry `BANK_POLICY_SOURCE` (`form:case_input.json#bank_policy`), and the form
  keeps them in their own sections away from 감정평가액 and the loan request. Do
  not fold them together.
- **No threshold is ever written in Python.** Every number a rule reads comes
  from `policy_config.yaml` (INV-4), which carries a version, a date, and a
  provenance tag per value: `bank` (stated by the bank), `fixture` (a placeholder
  from the scenario set) or `inferred` (fitted to the 13 fixture cases). Most are
  still placeholders, and `authority.hq_max` in particular is a guess inside a
  window the fixture leaves open — read the file's header before letting any of
  them decide anything. `tests/test_policy.py::test_thresholds_are_not_hard_coded`
  fails if a number creeps back into code.
- **A policy flag is an observation, not a verdict.** `check_policy` returns
  `warn`, never `fail`: `GRADE_AT_OR_BELOW_CUTOFF` says a grade crossed a line,
  and whether that declines the loan is stage 6's — a person. Stage 5 also owes a
  recommendation and a routing reason; neither is built, because both are
  decisions (§13).
- **Every abstention must set `DerivedValue.cause`.** `input` means an operand
  did not arrive; `domain` means the data was sound and the answer is genuinely
  undefined (자본잠식, no interest expense). V-30 reads it — only `input` counts
  against confidence — and a new abstention that forgets it is silently scored
  as a pipeline failure. See `agents/confidence.py`.
- **Every member of a `Derived` sub-model must be `DerivedValue`-shaped.** The
  orchestrator print loop and `confidence.eval_confidence` both dump a layer and
  index `value["reason"]` on each member, so a field that is anything else
  raises there rather than at its definition.
- **Paths never depend on cwd.** Every module resolves from `Path(__file__)`.
- **`Raw Files/` is gitignored**, so the case folders, the scenario fixture set
  (`sample_cases_v0_2_scenarios.json`, `x_case.json`, `y_case.json`) and the two
  filings are local-only and unrecoverable from git. So is `WORKLOG.md`.
- **Case1 and Case2 no longer run.** They have filings and no `no_filing` block,
  so `process` raises. The fixture cases under `Raw Files/x_case.json` are the
  live examples now; see `archived/README.md` to bring the filing path back.
- **Form help text lives on the schema, not the form.** Each field's
  `Field(description=..., json_schema_extra={"code": ..., "path": ...})` in
  `agents/schema.py` is what `ui/form.py` renders. Change the schema to change
  the form; they cannot drift because they are one object.

### Correctness rules the code deliberately enforces

Do not "simplify" these — each is load-bearing and documented at its site:

- **Always ask permission before running a paid path or modifying a cache key.** The project runs on a spent budget; do not execute commands that risk an LLM call or invalidate cached responses without explicit user consent.
- **Abstain, never guess.** A null is a correct answer; an invented value is not.
- **A non-positive denominator is unevaluable, not extreme.** A 자본잠식 company
  divided by negative equity reports a large *negative* 부채비율, which sorts as
  less leveraged than a healthy one under any threshold.
- **A number in parentheses is negative.** Dropping the sign breaks 자산 = 부채 + 자본.
- **A typed number says it was typed.** Every form-supplied `LineItem` carries
  `source: form:case_input.json` via `_from_form`. A hand-entered figure must
  never be able to name a filing as its origin.
- **`resolve_corp` refuses to pick between multiple name matches**, and
  `case_dir_for` raises when two folders claim one company. A wrong `corp_code`
  silently attaches another company's registration number to the case.
- **An existing bank model is invoked, never reimplemented.** Nothing here
  derives a grade or a PD from the ratios. V-25 is out of the contracts entirely
  (`archived/rating.py`) — nothing read it, so it only invited a placeholder.

## Conventions

- Python 3.13, `uv` for everything. Dependencies in `pyproject.toml`; pytest
  gets `pythonpath = ["."]` from there.
- `.env` supplies `DART_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`,
  `ANTHROPIC_API_KEY`, and the `LANGSMITH_*` set. Only key *names* belong in
  documentation or displayed output.
- **Every domain term is written `English (Korean)`, every time it appears** —
  tax base (과세표준), appraised value (감정평가액), capital erosion (자본잠식),
  registered amount (설정금액) — in prose, in comments, and in UI labels alike.
  Neither half is safe alone. The English is a translation someone chose, and
  choosing it silently loses the distinction the Korean makes: 과세표준 is not
  "revenue" and 설정금액 is not "value". Bare Korean instead leaves the sentence
  unreadable to a reviewer who does not read it, which is how a wrong field
  mapping survives review. Identifiers stay ASCII; the pairing governs the text
  around them.
- Comments here explain *why a wrong-looking choice is right* — the refusals in
  `ratios.recognized_value`, the deferred chain build in `tools/industry.py`, the
  floor on a lien deduction. Match that register: state the failure the code is
  avoiding, not what the line does.
