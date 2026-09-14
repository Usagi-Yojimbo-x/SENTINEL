# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Read first

`PROJECT_SPEC.md` is the as-built specification — contracts, module boundaries,
sourcing rules, and §13's list of what is deliberately *not* built. It is
authoritative on design intent; this file covers operating the repo.
`WORKLOG.md` (gitignored, local) holds the dated status and cost notes.

## Standing constraint: no API credit

The project runs on a spent budget. Every paid response is cached to disk and
re-read offline, and **the working assumption for any command is that it must
not re-spend.** Two consequences that shape day-to-day work here:

- `cache/llm/parsed/` is **gitignored and untracked** (12 entries today). It is
  the only copy of every paid extraction. Deleting or invalidating it costs real
  money to regenerate. `cache/llm/raw/` has 2 tracked entries; the rest is not
  recoverable from git.
- `cache/llm/industry/` is the **second paid path** (2 entries, one per case),
  and also gitignored — it quotes the filings verbatim. It holds the industry
  (업종) screen's answers. Its key is built from the screen's own prompt and
  `IndustryScreen`, so it can neither collide with nor invalidate `parsed/`.
- The cache key is `sha256(file hash · model id · prompt text · schema JSON)`
  (`agents/utils.py`). **Editing a prompt in `agents/agents_config.yml` or a
  field on a cached schema (`Extracted`, `FilingNotes`) silently invalidates
  those entries and the next run bills.** There is no version number to bump —
  the invalidation is the design — so treat edits to those two surfaces as
  spending decisions, not refactors.

Everything else is free: the form, DART (its own API key is free), and an XML
filing's statements read from ACODE.

## Commands

`agents/` uses relative imports, so `-m` is required — a plain file path puts
`agents/` on `sys.path` instead of the repo root.

```bash
# Free — no model call. Use these to inspect the pipeline.
uv run streamlit run ui/form.py          # fill in a case, writes case_input.json
uv run python -m agents.inventory        # walk + classify a case folder
uv run python -m agents.dart             # DART lookup: profile + filing list
uv run python -m agents.dart_xml         # filing XML -> prompt blocks
uv run python -m agents.dart_financials  # 재무제표 from ACODE, no model call
uv run python -m eval.score              # balance-sheet invariants over eval/runs
uv run python -m agents.ratios           # legacy ratios over eval/runs (see below)

# Bills only on a cache miss; currently all hits.
uv run python -m agents.processing_agent # form + filing -> CreditCase
uv run python -m agents.orchestrator     # + L2/L4 derived + L3 rating + 업종 screen
uv run python -m agents.retrieval        # policy index (paid once; parked)
```

Tests:

```bash
uv run pytest -q
uv run pytest -q tests/test_utils.py::test_no_row_is_dropped   # single test
```

**Expected baseline is `1 failed, 66 passed, 2 skipped, 2 xfailed`.** The failure
is the known `table_to_md` continuation-table bug (a table spanning a PDF page
break loses a data row); it does not affect DART XML filings, which read a real
`<THEAD>`. Do not "fix" the 2 xfails casually — they are `xfail(strict=True)`,
meaning fixing one turns it into a failure until you flip the marker. The 2
skips need `Raw Files/`, which is gitignored.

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
L2  Derived.fin        evaluate() — nothing in it was collected
L3  Rating             from the form — nothing in it was computed
L4  Derived.collateral V-26, reads an L0 appraisal × a bank policy ratio
L4  Derived.limit      V-27, reads L0 caps − exposure − the request
V-30 confidence.py   per-agent, computed from the finished contracts

case_handling.check_case   intake checks over L1: a free tenor cap, and the
                           industry (업종) screen, which is a model call
```

**The one structural rule:** processing does not import credit eval, and credit
eval does not import processing. `agents/orchestrator.py` is the only module
that knows both stages exist. Importing `agents.credit_eval_agent` must not pull
in LangChain, pdfplumber, or the DART client — it only divides numbers. Check it:

```bash
uv run python -c "
import sys, agents.credit_eval_agent
bad=[m for m in ('agents.processing_agent','agents.dart','pdfplumber','langchain') if m in sys.modules]
print('leaked:', ', '.join(bad) or 'none')"
```

### Where each number comes from

One name on the form (`corp_name`) is the key to everything DART supplies. The
filing then splits by representation, and that split is what stops the money:

| source | supplies | cost |
|---|---|---|
| the form | application, bureau, 납세, 감정평가액, 계열 여신, 과세표준, CRS rating | free |
| DART 기업개황 | `corp.*` — BRN, 업종코드, 설립일 | free |
| filing XML, ACODE | `fin.statements`, exposure borrowings | free |
| filing 주석, model | `collateral[]` rows, `guarantee` | **paid** |
| PDF filing, model | the whole `Extracted` — fallback path only | **paid** |
| 회사의 개요 + 업종코드, model | the industry (업종) screen's tier | **paid** |

DART tags every statement row with a stable `ACODE` (자산총계 is
`11500000010000` across FY2023/24/25 alike), so `agents/dart_financials.py`
looks fields up rather than reading Korean labels. 주석 tables carry the sentinel
`99999999999999` — no code — which is why they are the one thing still sent to a
model. A PDF has none of this structure and goes to a model whole; that is the
fallback, live today only for Case1's 이앤케이 filing.

### Gotchas that cost time

- **`agents/ratios.py` holds two unrelated systems.** Above the
  `# --- L2 derived variables ---` banner: `ratios()` / `calc_ratios()`, legacy,
  reads saved JSON from `eval/runs/`, produces `current_ratio` / `quick_ratio` /
  `debt_to_equity` / `equity_ratio`. Below it: `derive()`, reads a `CreditCase`,
  produces V-21…V-24. `python -m agents.ratios` runs the *legacy* one. They
  share a module only because both are arithmetic over normalized line items.
- **Never read `LineItem.value` directly.** Units vary per line (원/천원/만원/
  백만원) and V-23/V-24 span fiscal years by definition. All cross-line and
  cross-year arithmetic goes through `eval.score.normalize`, whose `UNIT_SCALE`
  is the only accepted vocabulary — an unrecognised unit abstains the whole
  total rather than silently understating it.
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
- **Every abstention must set `DerivedValue.cause`.** `input` means an operand
  did not arrive; `domain` means the data was sound and the answer is genuinely
  undefined (자본잠식, no interest expense). V-30 reads it — only `input` counts
  against confidence — and a new abstention that forgets it is silently scored
  as a pipeline failure. See `agents/confidence.py`.
- **Every member of a `Derived` sub-model must be `DerivedValue`-shaped.** The
  orchestrator print loop and `confidence.eval_confidence` both dump a layer and
  index `value["reason"]` on each member, so a field that is anything else
  raises there rather than at its definition.
- **Paths never depend on cwd.** Every module resolves from `Path(__file__)`;
  `FileRecord.path` is stored relative to `REPO_ROOT` and must be rejoined
  before opening. Filenames are NFC-normalized on the way in, since macOS may
  store NFD.
- **`Raw Files/` is gitignored**, so the two case folders and their filings are
  local-only and unrecoverable from git. So is `WORKLOG.md`.
- **Form help text lives on the schema, not the form.** Each field's
  `Field(description=..., json_schema_extra={"code": ..., "path": ...})` in
  `agents/schema.py` is what `ui/form.py` renders. Change the schema to change
  the form; they cannot drift because they are one object.

### Correctness rules the code deliberately enforces

Do not "simplify" these — each is load-bearing and documented at its site:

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
  derives a grade or a PD from the ratios — the CRS owns them and the form
  carries its response verbatim.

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
  `dart_financials.py`, the ordering in `merge_statements`, the raw-JSON read in
  `case_corp_name`. Match that register: state the failure the code is avoiding,
  not what the line does.
