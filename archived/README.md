# archived/

Code and corpora that nothing on the live path reaches. Moved rather than
deleted: each was built deliberately, each may come back, and a deleted file in
a gitignored-heavy repo is a file nobody can read the reasoning of later.

Nothing under `agents/` imports anything here. The reverse is allowed —
`legacy_ratios.py` imports the formula table it always used — so these stay
runnable from the repo root.

| what | why it is here |
|---|---|
| `retrieval.py` | The policy-corpus index. Paid once, then parked. PROJECT_SPEC §13: retrieval over `policy/` supplies overlay rules and clause citations for a rationale, **not the rating** — that question is settled, so nothing calls it. It is also the only thing that needed `langchain-google-genai` and `langchain-text-splitters`. |
| `policy/` | The two credit-rating methodology PDFs it indexed — NICE디앤비 and 이크레더블. `agents/schema.py` still cites the NICE one as the source of the `CORP_GRADE` scale (AAA down to D with ± notches); the citation names this path. |
| `dart.py` | The DART OpenAPI client — corp code, 기업개황, 공시검색, 원본파일. Free to call, but nothing calls it: `process` no longer resolves a company, because `CaseInput.no_filing` carries `corp.*` directly. It also holds `download_filing` / `fetch_filings`, which are how `Raw Files/` got populated in the first place — the only way back to a real filing. |
| `dart_xml.py` | A filing's XML into ordered text and table blocks, with section locators. Input to the 주석 chain. |
| `dart_financials.py` | 재무상태표 and 손익계산서 read from a filing's own ACODE tags — free and deterministic, the branch that kept statements away from a model. |
| `agents_config.yml` | The extraction prompts (`templates`, `note_templates`) and the model config for them. **Its text is inside the cache key of the 12 entries in `cache/llm/parsed/`** — editing it would strand them even though nothing reads them today. |
| `pdf_tools.py` | PDF text and table extraction, and the markdown rendering. Carries the known `table_to_md` continuation-table bug. |
| `inventory_walk.py` | Walking a case folder, hashing every file, classifying what it is. `agents/inventory.py` kept only the `case_input.json` reader. |
| `test_pdf_tools.py` | The suite for `pdf_tools.py`, including the documented failure and two `xfail(strict=True)` markers. Not collected by default — `pyproject.toml` sets `testpaths = ["tests"]`. |
| `legacy_ratios.py` | `calc_ratios`, which walked `eval/runs/` producing current / quick / debt-to-equity / equity ratios. Those runs are frozen (§13) — `eval/run.py` was their only writer and is gone — so nothing produces new input and nothing consumes the output. **Its formula table did not come with it**: `RATIOS` and `ratios()` stay in `agents/tools/ratios.py` because V-21's `debt_ratio` delegates to them for the non-positive-denominator guard. |

Run something here with the repo root on the path, e.g.
`uv run python -m archived.legacy_ratios` or
`uv run pytest -q archived/test_pdf_tools.py`.

## Bringing the filing path back

`process` raises on a case with no `no_filing` block, which is every case that
has a real filing — Case1 and Case2 included. To undo that: move `dart*.py`,
`agents_config.yml`, `pdf_tools.py` and `inventory_walk.py` back under `agents/`,
restore the extraction half of `processing_agent.py` and the filing section of
`ui/form.py` from git history (both were removed in one commit), and put
`build_chain` back where two chains can share it — it now lives inside
`agents/tools/industry.py`, its only caller.

The 12 paid extractions in `cache/llm/parsed/` would then be live again, which is
why nothing here and nothing about that cache was deleted.
