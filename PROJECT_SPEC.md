# SENTINEL — Project Specification

As-built. This describes the system as it exists in this repository today —
its contracts, its module boundaries, and the rules it holds itself to.
It is not a roadmap: gaps are listed in §13 without being designed.
For chronological status, dated hand-checks, and cost notes, see the
(gitignored, local) `WORKLOG.md`.

## 1. Purpose and scope

SENTINEL ingests a Korean SME's credit-application documents and produces the
structured input a credit decision is made from. The pipeline has two stages:

1. **Processing** — a filled form plus the company's DART filing → a
   `CreditCase`. The form supplies what no document answers; the filing supplies
   what it prints.
2. **Credit Eval** — `CreditCase` → derived variables. The rating comes from the
   bank's own CRS, which the form stands in for; no decision is made (§13).

**Standing constraint: no API credit.** Every paid call is cached to disk and
re-read offline. Nothing here re-spends to re-inspect a result already paid
for.

## 2. Module map and dependency direction

| module | role | costs money |
|---|---|---|
| `ui/form.py` | the input form — writes `case_input.json` | no |
| `agents/inventory.py` | read `case_input.json` into a `CaseInput` | no |
| `agents/utils.py` | config loading and the paid-response cache | no |
| `agents/schema.py` | the three data contracts — `Extracted`, `CreditCase`, `Derived`, plus `Rating` | no |
| `agents/processing_agent.py` | stages 0–3 — form → `CreditCase`, L2, the filters | **yes**, via the screen |
| `agents/tools/filtering.py` | stage 3 — V-03's tenor cap, deterministic | no |
| `agents/tools/industry.py` | stage 3 — the industry (업종) screen | **yes** |
| `agents/tools/ratios.py` | the arithmetic behind stages 2 and 4; L2 and L4 variables | no |
| `agents/tools/policy.py` | stage 5 — every threshold, read from `policy_config.yaml` | no |
| `agents/risk_agent.py` | stages 4–5 — `assess` for the L4 variables, `check` for the policy flags | no |
| `agents/confidence.py` | V-30 — per-agent confidence and INV-3 rationale | no |
| `agents/orchestrator.py` | the only module that knows every stage | yes, via processing |
| `eval/score.py` | unit normalization + balance-sheet invariants | no |

Everything the pipeline no longer reaches is under `archived/`, with a README
saying why each thing is there: the DART client and both filing readers, the
extraction prompts, the PDF tools and their suite, the case-folder walk, the
policy corpus and its index, and the legacy ratios. **`agents/` contains only
what a live run touches.** The cost of that leanness is stated plainly:
`process` now raises on any case without a `no_filing` block, so Case1 and Case2
do not run, and the 12 paid extractions in `cache/llm/parsed/` are unreachable
until the filing path is restored. They are kept, not deleted.

**Three things are agents — `processing_agent`, `risk_agent`, `orchestrator` —
and everything else is a tool.** The division follows the bank's stage model
(`context_docs/stages.md`) rather than the contract layers: processing owns
stages 0 to 3, risk owns stage 4 (and would own stage 5), and the orchestrator
composes them, assembles `Derived` from both agents' halves, and enforces INV-3.
A tool is a plain typed function with one job, no orchestration inside, and
contracts at both ends. None is a LangChain `@tool` yet; wiring them up that way
would turn the agents into model-driven loops and bill on runs that are free
today.

The layout enforces one rule: **`agents/tools/ratios.py` imports only
contracts.** Computing a ratio must never load the whole extraction stack —
LangChain, pdfplumber, the DART client — into a module that only divides
numbers, and because `risk_agent` imports nothing but that module and the
schema, it inherits the guarantee. Neither agent can reach the other through the
arithmetic they share. `tools/industry.py` does need `build_chain`, and imports
it from `processing_agent` at call time rather than at module scope, so
importing `agents.tools` stays cheap for anything that only wants the
deterministic half. §9 shows this is checked, not just asserted.

## 3. Data flow

```
ui/form.py  →  CaseN/case_input.json ──────────────┐
                                                   │
corp_name → DART ─┬─ 기업개황 ────────── corp.*     │
                  └─ 감사보고서 ─┬─ ACODE 재무제표  │   (free)
                                └─ 주석 → model    │   (paid)
                                                   │
                                              process()
                                                   │
                                            CreditCase (L1)
                                            │
                                       evaluate            form.rating
                                            │                   │
                                      Derived (L2)         Rating (L3)
```

One name on the form is the key to everything DART supplies: 사업자등록번호,
업종코드, 설립일, 대표자, 주소, and the filing itself. The filing then has two
paths, chosen by representation — a DART XML has its numbers read from its own
account codes and only its 주석 sent to a model (§6); a PDF has no such structure
and goes to a model whole. Everything downstream of `Extracted` is identical
either way.

`merge_statements` (`agents/case.py:76`) applies filings **oldest first**, so a
정정 (amendment) or a later report's restated 전기 supersedes the same fiscal
year rather than being dropped — the last write for a given `fy` wins.

## 4. Data contracts

`agents/schema.py` layers five models across four levels:

- **`CaseInput`** — L0, the form. One `case_input.json` per case folder, holding
  everything no document answers. Each field carries its own format explanation
  and variable code on `Field(...)`, which is what `ui/form.py` renders — so the
  help a person reads and the contract the pipeline validates are one object.

- **`Extracted`** — exactly what one 감사보고서 states, and nothing else.
  `FilingNotes` is its 주석 half, the part a model still reads (§6).
- **`CreditCase`** — the credit-eval stage's input contract (L1). Every field is
  either populated or explicitly `None`/`[]` meaning "no source document exists
  for this case," never "skipped."
- **`Derived`** — L2, computed from a `CreditCase`. Nothing in it was collected.
- **`Rating`** — L3, fetched from the CRS. Nothing in it was computed.

Each level is fenced off in `schema.py` by a banner comment, because the
distinction is the point: what a filing said, what arithmetic concluded, and
what another model decided are three different kinds of claim.

### The 18 intake variables — V-01 to V-18

The manuscript enumerates these in §1 of its own data dictionary, and the
numbering here is its numbering, field for field. (Build Pack v0.1, §1; the PDF
and a markdown conversion of pp. 4–6 sit in `context_docs/`, which is gitignored
— cite it, but do not assume a reader can open it.) An earlier revision of this
spec claimed the manuscript reserved the range without enumerating it, and
assigned a different order; that was wrong, and every L0 code moved when it was
corrected.

**Eleven of the eighteen come from the form** — those are the ones whose real
source is a system this project cannot reach.

Five origins: `form` (typed into `ui/form.py`) · `parsed` (read from a filing's
own markup, no model call) · `extracted` (read off a document by a model) ·
`DART` (fetched from the OpenAPI, free) · `computed` (arithmetic over others).

| code | field | origin | source |
|---|---|---|---|
| V-01 | `application.amount` | **form** | the applicant |
| V-02 | `application.purpose` | **form** | the applicant |
| V-03 | `application.tenor_months` | **form** | the applicant |
| V-04 | `corp.reg_number` | DART | `company.json` 기업개황, keyed off `corp_name` |
| V-05 | `corp.industry_code` | DART | same |
| V-06 | `corp.years_in_business` | computed | `est_dt` → `years_between(established_date, as_of)` |
| V-07 | `fin.statements[3y]` | parsed \| extracted | ACODE for an XML filing, a model for a PDF (§6) |
| V-08 | `fin.vat_revenue[3y]` | **form** | 부가가치세과세표준증명원 |
| V-09 | `cb.corp_grade` | **form** | KED / NICE |
| V-10 | `cb.corp_delinquency` | **form** | same |
| V-11 | `cb.ceo_grade` | **form** | same |
| V-12 | `cb.ceo_delinquency` | **form** | same |
| V-13 | `tax.*` | **form** | 납세증명서 (국세) + 지방세납세증명서 |
| V-14 | `collateral[]` rows | extracted | 주석 제공받은 담보자산 (설정금액) |
| V-15 | `collateral[i].appraised_value` | **form** | 감정평가서 |
| V-16 | `guarantee` | extracted | 주석 우발채무와 약정사항 |
| V-17 | `exposure.existing_total` | parsed → computed | 재무상태표 ACODE 단기차입금 / 장기차입금 / 유동성장기부채, summed by `total_exposure` |
| V-18 | `exposure.group_total` | **form** | the bank's exposure system |

`corp_name` is not itself a variable — it is the DART key that seeds V-04–V-06
and locates the filing behind V-07, V-14, V-16, and V-17. `as_of` is an
evaluation parameter, not a variable. V-19 does not exist: the manuscript's L0
ends at V-18. V-20 (a completeness checklist) is not built; see §13.

`corp.business_purpose` carries no code either, and the manuscript names no
variable for it. It is the 일반사항 / 회사의 개요 sentence of the newest filing,
read straight out of the document by `processing_agent.business_purpose` — free,
never a model call, on the same principle that keeps ACODE statements off a
model. It exists because V-05 is not a description of the business (§12), and
the industry (업종) screen needs one it can quote.

#### Divergences from the manuscript

Matching the numbering makes semantic drift *harder* to notice, not easier, so
the places where this repo and the manuscript disagree are named here rather
than left to be rediscovered.

- **V-17 source.** The manuscript takes `exposure.existing_total` from the Bank
  core system. This repo has no core-system access and instead parses the
  borrowing lines from 재무상태표 via ACODE and sums them. An earlier revision
  gave those lines a code of their own; they are a provenance fact about V-17,
  not a variable, since no rule references them.
- **V-13 granularity.** The manuscript names only `tax.arrears_flag`; the repo's
  `TaxStatus` also carries `arrears_amount` and `as_of`. Those are attributes of
  V-13, not variables. The manuscript's intake validation for it — 증명서 date
  within 30 days — is not enforced anywhere here.
- **V-02 enum.** The manuscript has `{working_capital, facility, refinance}`
  plus an open question (TBD-E02) about further categories. `PURPOSE` here is
  Working Capital Revolving (운전자금 한도대출) · Working Capital Amortising
  (운전자금 분할상환) · Facility (시설자금) — **one value per tenor cap**, which
  is what makes V-03's check a lookup rather than a judgement. Working capital
  splits because its two repayment structures carry different maximum tenors,
  and a single 운전자금 value would leave a 24-month request unjudgeable: inside
  one bound and twice the other. 창업자금 was a category the manuscript never
  named and is gone; 대환 was named and is gone too, so a refinancing
  application has nowhere to go until a cap for it exists. §13 records the trade.
- **V-03 max tenor.** TBD-E03, answered: revolving 12 months, amortising 36 (60
  with written justification), facility 120. `agents/tools/filtering.py` holds the
  numbers and reports a finding per case; its table is keyed on `PURPOSE` and
  indexed directly, so a purpose added without a cap raises in a test instead of
  passing every tenor. INV-4 puts thresholds in a versioned `policy_config.yaml`;
  that file is still unbuilt (§13), and the constants name it as where they
  belong. Two parts of the answer are not encoded — "annually renewable" is a
  renewal event rather than a bound on a tenor a form carries, and a facility's
  1–3 year grace period needs a field the schema does not have.
- **V-16 verification.** The manuscript expects a KODIT/KIBO letter verified
  through the issuer's API. Here it is read out of 주석 with no verification
  step, and §13 records that nothing checks it against reality.

### Derived (L2) variables

Formulas and null conditions, from `agents/tools/ratios.py`:

| id | field | formula | returns null when |
|---|---|---|---|
| V-21 | `fin.debt_ratio` | 부채총계 / 자본총계 × 100, latest FY | 자본잠식 (equity ≤ 0), or an operand missing |
| V-22 | `fin.interest_coverage` | 영업이익 / 이자비용, latest FY | 이자비용 ≤ 0, or an operand missing |
| V-23 | `fin.revenue_trend` | 매출 CAGR over `len(fy)−1` intervals | fewer than 2 fiscal years, or 매출 ≤ 0 in the base year |
| V-24 | `fin.vat_gap` | \|매출액 − 과세표준\| / 과세표준 × 100, **per fiscal year** | that year lacks either figure, its 과세표준 is ≤ 0, or a 과세기간's 단위 does not scale |

Every null carries a `reason`. `fy` records exactly which fiscal years were
used — a two-year "CAGR" is really a one-year growth rate, and `fy` is the
only thing that lets a reader tell the two apart.

V-24 is a `DerivedSeries` rather than a `DerivedValue`: it produces one figure
per fiscal year, and a year it could not evaluate appears in `skipped` with the
cause. A gap computed for one year out of three is not the same answer as one
computed for all three, and without `skipped` a reader cannot tell which they
are holding. The gap is also unsigned by construction, so it cannot say which
of the two figures is larger — under-declared revenue and an ordinary 면세 mix
produce the same number.

### The rating (L3)

| id | field | origin | source |
|---|---|---|---|
| V-25 | `rating.grade` / `.pd` | **form** | the bank's CRS, entered as it returned them |

L3 is neither read from a document nor computed from L2 — it is another model's
output, which is why `Rating` sits in its own fence in `agents/schema.py` rather
than on `Derived`, whose contract is that nothing in it was collected. It also
stays off `CreditCase`: `process` returns the two side by side, because the L1
input contract must not carry a judgement made elsewhere.

The CRS is the bank's internal obligor model, reached by an internal call inside
a segregated network. It is invoked and never reimplemented: its output is
consumed as given, not re-weighted and not overridden. **The grade is therefore
not derivable from the L2 variables** — mapping 부채비율 onto a grade here would
rebuild a model whose governance sits with the bank's credit risk function. The
form carries the response; nothing in this repo derives a grade.

### Collateral and limits (L4)

| id | field | formula | returns null when |
|---|---|---|---|
| V-26 | `collateral.recognized_value` | Σ 감정평가액 × 담보인정비율, **summed over 종류** | a 종류 has an 감정평가액 but no ratio, a 감정평가액's 단위 does not scale, one 종류 carries conflicting 감정평가액, or the case has no collateral rows |
| V-27 | `limit.headroom` | min over caps of (여신한도 − 기존 여신 − 계열 여신 − 신청금액) | neither 여신한도 is entered, `exposure.existing_total` is null, or an operand's 단위 does not scale |

L4 rather than L2 because both read L0 inputs and a bank policy figure instead of
the statements.

**V-27 reports the binding cap, not a single limit.** R-31 reads a breach of
either 동일인 한도 or 동일차주(계열) 한도, and a case can sit comfortably inside
one while breaching the other, so the headline number is the minimum and
`components` carries both. A negative headroom is returned **signed** rather than
abstained — a breach is the result R-31 exists to read, and it orders correctly.
That is the `interest_coverage` rule, not the `debt_ratio` one: nothing here is a
denominator.

Its two nulls are treated oppositely, and the asymmetry is the point. A null
`exposure.existing_total` means `total_exposure` could not compute one, so V-27
abstains rather than reading it as no debt. A blank `exposure.group_total` means
there is no 계열 — the form says to leave it blank in that case — so it counts as
zero. One is a gap, the other is a fact.

**It sums by 종류, not by row.** The form supplies one 감정평가서 figure per
class and `process` broadcasts it onto every row of that class — correctly, since
each 부동산 row really is covered by the 부동산 appraisal. Summing row-wise would
then count one appraisal once per row. Row count is not a count of assets in any
case: the 주석 chain harvests the same pledge from more than one note (§13).
Grouping by 종류 makes both problems unreachable rather than guarded against.

`components` carries one entry per 종류 — its 감정평가액, its ratio, and what it
contributed, or the reason it contributed nothing. It survives an abstention on
purpose: a reader handed a bare null cannot tell a missing appraisal from a
missing policy, and those have different fixes.

A missing 감정평가액 excludes its 종류 and lets the rest total; a missing
담보인정비율 abstains the whole figure. The asymmetry is deliberate — an absent
appraisal is a fact about the case, while an absent ratio is a gap in policy, and
treating it as zero would understate 담보인정가액 with nothing on the output
saying why.

### Confidence (V-30)

| id | field | formula | returns null when |
|---|---|---|---|
| V-30 | `agents[i].confidence` | rule-check pass-rate × extraction quality, per agent | no statements to check, or no variable was derived |

Computed in `agents/confidence.py` from a finished contract — `CreditCase` for
the processing agent, `Derived` for credit eval — rather than by instrumenting
either stage. That is what keeps the module free of LangChain, pdfplumber, and
the DART client, so credit eval can import it without breaking §2.

**Never a model's self-report.** The manuscript says "NOT LLM self-report
alone", and nothing here asks a model how well it did. The factors are checks
that can fail: the balance-sheet identities, which catch a *wrong* number rather
than a missing one, and the share of the statement contract that came back
populated.

**A correct abstention is not low confidence.** `DerivedValue.cause` separates
two kinds: `input` (an operand did not arrive) and `domain` (the operands were
sound and the answer is genuinely undefined). Only `input` counts against an
agent. Case2 is the worked example: 에이유씨 is in 자본잠식, so `debt_ratio`
abstains, and that is the pipeline working. Counting it as a miss would read
5/6 = 0.83, fall under the manuscript's `confidence_min: 0.85`, and route a
correct result to a human under R-53.

A `skip` is excluded from the rule-check denominator rather than counted as a
failure — §9 already establishes that a skipped identity is unevaluable, not
false. 주석 coverage is recorded as evidence but is **not** a factor: a company
can legitimately have no guarantees.

INV-3 is enforced in `orchestrator.run`, which raises if an agent reports
neither a confidence nor a reason, or a confidence with no rationale. That is
the only place in the pipeline able to reject an output, which is what the
invariant asks for.

### The industry screen

`IndustryScreen` is the one judgement in the repo — neither collected nor
computed. It puts an applicant on the bank's **restricted** list (hard
exclusion), its **watch** list (permitted, with elevated review and reduced
advance rates), or neither (**clear**).

**A model decides it, and the lists are a prompt rather than a table.** Most of
what they name is not a sector: "unlicensed" lending is a licence, "speculative"
acquisition is an intent, and a sanctioned entity is an identity. None of the
three is expressible as an industry code, and a keyword list for them would
either miss every case or fire on every licensed lender. Six of the thirteen
categories map to a KSIC prefix at all; the rest do not.

**It reads two inputs and says which one decided.** `corp.industry_code` (V-05)
is what DART has registered; `corp.business_purpose` is what the newest filing
says the company does. They disagree in the live data — see §12 — so
`IndustryScreen.source` records whether the tier rests on the filing's words or
on the code, and the finding repeats it in prose. The prompt is explicit that
the words win.

**The judgement is checkable because the quote is.** `evidence` must be a span
copied out of the text the model was shown. `confidence.industry_confidence`
squashes whitespace on both sides and asserts the span is really there — a
citation that is not in the source is a fabricated judgement, and it is the one
failure a model-backed screen has that a lookup table does not. That check, not
the model's opinion of its own answer, is the V-30 factor: INV-3 says "NOT LLM
self-report alone", so `IndustryScreen` carries no `confidence` field for the
same reason `Rating` does not. Scoring the citation does not score the
conclusion — a real quote can still be read into the wrong tier — so it bounds
the damage rather than removing it, which is part of why nothing routes on it.

**No text, no call.** A filing that states no business purpose leaves the
registered code as the only input, and screening on that alone would be a
judgement with nothing behind it that also billed for the privilege. The screen
returns `skip` and says so.

## 5. Sourcing rules

Five rules that were settled deliberately, each a constraint on future work
rather than a passing note:

- **Financial figures come out of the document, not an API.** DART's 재무정보
  endpoints (`fnlttSinglAcnt` and friends) cover 상장법인 정기보고서 only.
  Both companies in this project are 비상장 외부감사 대상, for which those
  endpoints return `013 조회된 데이타가 없습니다` (`agents/dart.py:9-11`).
- **사업자등록번호 comes from DART, not from a 사업자등록증.** `process`
  resolves the company the form names and takes the BRN from 기업개황. A
  사업자등록증 scan sitting in the same case folder can name a different company
  than the filing — that has been observed in this project's own data — so no
  scan is read at all any more (§13).
- **부가세 신고매출 is not in a 감사보고서.** The only 부가가치세 line item
  there is 부가가치세대급금, a balance-sheet asset, not declared revenue.
  Declared revenue needs a 부가가치세과세표준증명원, a separate document. The
  form field for it is not audited 매출액 retyped: 과세표준 excludes 면세
  supplies and picks up taxable non-revenue supplies such as 고정자산 매각, so a
  figure matching 매출액 exactly would be the unrealistic one and V-24 would read
  zero for the wrong reason.
- **설정금액 ≠ 감정평가액.** No filing prints an appraisal.
  `registered_amount` is the encumbrance registered against the collateral
  asset; `appraised_value` is mocked pending a real 감정평가서.
- **An existing bank model is invoked, never reimplemented.** The CRS owns the
  grade and the PD. They are entered on the form as the model returned them —
  nothing in this repo computes a grade from the ratios, because that would
  rebuild a model whose governance sits with the bank's credit risk function.
- **A policy number says whose policy it is.** 담보인정비율 is neither read off
  a document nor stated by the applicant — it is the bank's own 여신 정책, and it
  arrives on the same `case_input.json` as everything the applicant says. The
  filename therefore cannot separate them, so the source string does:
  `BANK_POLICY_SOURCE` (`form:case_input.json#bank_policy`) rather than
  `FORM_SOURCE`, recorded on `DerivedTotal.policy`. The form keeps 감정평가액 and
  담보인정비율 in separate sections for the same reason: an appraiser measured
  one, the bank decided the other.
- **A typed number says it was typed.** Every `LineItem` the form supplies
  carries `source: form:case_input.json`. Provenance is the whole reason
  `LineItem` has four fields beyond its value, and a hand-entered figure must
  never be able to name a filing as its origin.

## 6. Documents and representations

`inventory.KIND` accepts `pdf`, `image`, `xml`. `DOC_TYPE` is one of
`audit_report`, `business_registration`, `vat_revenue`, `unknown`, classified
from page-1 text (PDF), `<DOCUMENT-NAME>`/`<TITLE>` (XML), or the filename
(image). Only `audit_report` is read: the form supplies what the other two used
to be extracted for, so no scan reaches a model any more.

**DART XML is preferred over the PDF the web viewer offers.** As
`agents/dart_xml.py` states, the XML keeps three things the PDF throws away:
`<THEAD>` column headers (so 당기/전기 are labelled instead of inferred from
column position), `AUNIT` on the 단위 cell (so scale is read, not guessed), and
whole tables (so nothing splits at a page break and no data row gets
mis-promoted into a header slot).

**And more than preferred: for an XML filing the statements are not sent to a
model at all.** DART tags every financial-statement row with `ACODE`, its own
account key, and the codes are stable — 자산총계 is `11500000010000` in the
FY2023, FY2024, and FY2025 filings alike. `agents/dart_financials.py` looks the
fields up rather than reading their labels, which removes both the cost and the
failure mode of asking a model to recognise a Korean account name.

Four things that module refuses to infer:

- **Which column is 당기** comes from the expanded `<THEAD>`, never from column
  position. A `COLSPAN` of 2 over "제 33 (당) 기" means the label spans two
  columns; reading position instead files 전기's numbers under 당기's year.
- **A label match is scoped to one statement table.** 매입채무 is a 재무상태표
  line *and* appears in the 현금흐름표 as 매입채무의증가(감소); a document-wide
  scan reads that cash-flow movement as a balance.
- **A number in parentheses is negative** — see §8.
- **`filing_date` comes from the 접수번호 in the filename, not `<SUMMARY>`.**
  The FY2023 filing carries `20240701` in SUMMARY but was received `20240715`,
  and `merge_statements` orders filings by this date, so a wrong one lets an
  original supersede its own 정정.

What is left for a model is 주석 — the only paid call in the pipeline. Those
tables carry the sentinel ACODE `99999999999999`: 담보, 우발채무, and 지급보증 are
prose, and `ceo_personal_guarantee` is true because of a *sentence*
("대표이사로부터 … 연대보증을 제공받고 있습니다") with no cell to read. So
`processing_agent.extract_filing_xml` reads the numbers for free and sends only
the 주석 blocks to the `note_templates` chain, filling `FilingNotes`. The prompt
drops to roughly two-thirds its former size and no longer contains a number any
ratio divides.

A PDF has none of this structure and still goes to a model whole, through the
`templates` chain. That is now a fallback rather than the primary path —
filings normally arrive from DART as XML — but a filing that exists only as a
scan is a real case, and Case1's 이앤케이 report is one today.
`processing_agent.extract_blocks` and `extract_filing` dispatch on `record.kind`;
everything downstream of `Extracted` is representation-blind.

## 7. Provenance and units

Every number is a `LineItem` carrying `value, unit, source, page, fy`. Prompt
blocks are headed `source:<file> page:<locator>`, optionally followed by
` unit:<단위>`; the system prompt instructs the model to copy both fields
verbatim from the block header rather than infer them
(`agents/agents_config.yml`). `page` is a printed page number for a scanned PDF
and a section path for a DART XML filing (e.g. `재 무 상 태 표/tbl:2`,
`주석/8. 우발채무와 약정사항/tbl:1`) — it is only meaningful together with
`source`, since locators repeat across documents.

A value read from ACODE carries the same locator shape as one a model would
have reported for the same table, so provenance does not change with the path
that produced it. A typed figure is marked instead of disguised: `_from_form` in
`agents/processing_agent.py` sets `source` to `form:case_input.json` and `page`
to `-`, so a number a person entered can never be mistaken for one read off a
filing.

All cross-year and cross-line arithmetic goes through `eval.score.normalize`
rather than reading `LineItem.value` directly, because units vary per line
(원, 천원, 백만원), and V-23 and V-24 span fiscal years by definition.

## 8. Correctness rules the code enforces

- **A correct abstention is not low confidence.** A variable that declines to
  answer because the data says so — 자본잠식, no interest expense, a
  non-positive 과세표준 — is the pipeline working, and V-30 scores it as a
  success. Only an abstention caused by a missing operand counts against an
  agent. Without that split, confidence would fall precisely when the abstain-
  never-guess rule was being honoured.
- **Abstain, never guess.** "A null is a correct answer; an invented value is
  not" — in both extraction chains (`agents/agents_config.yml`).
- **A number in parentheses is negative.** Dropping the sign breaks the
  accounting identity 자산 = 부채 + 자본.
- **A non-positive denominator makes a ratio unevaluable, not extreme**
  (`agents/tools/ratios.py`) — a 자본잠식 company divided by negative equity
  would otherwise report a large *negative* 부채비율, which sorts as less
  leveraged than a healthy company under any threshold.
- **An incomplete form is rejected before anything is spent.**
  `inventory.load_case_input` validates against `CaseInput` at the point of
  reading, so a bad grade, an out-of-range 개인신용평점, or a `pd` above 1 fails
  before a single DART call or model call is made on its behalf. The form
  refuses the same values at entry, so a person sees the error while still
  looking at the field.
- **An unrecognised unit abstains a total rather than silently understating
  it** — in `case.total_exposure`, and in V-24, where one unscalable 과세기간
  abstains its whole fiscal year rather than being dropped from the sum. A
  dropped period would understate the denominator and inflate the gap, turning
  a unit problem into a fabricated finding.
- **`vat_periods` slices by fiscal year, not by row.** A real 과세표준증명원
  files 제1기 and 제2기 separately, so keeping the first N rows would cut a
  year in half and halve its 과세표준 — a silently wrong V-24 denominator
  rather than an obviously missing one.
- **`resolve_corp` refuses to pick between multiple name matches.** A wrong
  `corp_code` would silently attach another company's registration number to
  the case.

## 9. Validation

`eval/score.py` runs three balance-sheet identities per fiscal year
(`assets_balance`, `assets_split`, `liabilities_split`) with a
`pass`/`fail`/`skip` result each, where `skip` means the identity was
unevaluable (an operand missing), not false. `tests/test_utils.py` covers the
pure markdown-rendering functions.

A third check now sits in the type system: **the form cannot express an invalid
case.** `corp_grade: "AAA+"`, `ceo_grade: 1200`, `pd: 1.4`, `grade: "16"`, a
negative 신청금액, a 0-month tenor, and an unlisted 자금용도 are each rejected by
`CaseInput` — as a `literal_error` or a bounds error — rather than coerced.

Current baseline: **1 failed, 66 passed, 2 skipped, 2 xfailed** — the failure is
the known `table_to_md` continuation-table bug (a table spanning a PDF page
break loses a data row), which does not affect DART XML filings since
`dart_xml.table_md` reads the real `<THEAD>` instead.

The ACODE path in §6 is checkable two ways, both free and both currently
clean:

- **The identities hold.** All three invariants pass in every fiscal year of
  all three 에이유씨 filings — 18 of 18, with the company in 자본잠식
  throughout, which is the case a dropped parenthesis would break first.
- **Two filings agree on the years they share.** Consecutive 감사보고서 overlap
  by a fiscal year, and the overlapping figures match exactly across
  independently parsed documents — FY2024 자산총계 is `189,664,875,990` in both
  the FY2024 and FY2025 filings. Two separate parses landing on one number is
  the strongest check available without a hand count.

The module-boundary claim in §2 is independently checkable: importing
`agents.tools.ratios` and `agents.risk_agent` must pull in neither
`agents.processing_agent`, pdfplumber, nor LangChain. It prints `leaked: none`.

## 10. Cost model and caching

The paid calls are LLM extraction (`agents/processing_agent.py`), the industry
(업종) screen (`agents/tools/industry.py`), and the one-time policy-corpus
embedding (`archived/retrieval.py`, parked). Three chains bill:

| chain | schema | config | fires on |
|---|---|---|---|
| `note_templates` | `FilingNotes` | `agents_config.yml` | a DART XML filing — its 주석 only |
| `templates` | `Extracted` | `agents_config.yml` | a PDF 감사보고서 — the whole filing, the fallback path |
| `templates` | `IndustryScreen` | `industry_config.yml` | one case with a `business_purpose`, once |

The screen's prompt lives in its own file rather than as a third key in
`agents_config.yml`, and the reason is the cache key below: a key added to that
file is harmless, but the file is where a prompt edit goes wrong, and separating
them means the screen can be rewritten freely without anyone having to prove
that the twelve paid extractions survived it.

Everything else is free: the form, DART, and an XML filing's statements read from
ACODE (§6). The vision chain is gone — it used to bill for every 사업자등록증 and
nothing ever read the result.

Cache key = sha256
of (file hash · model id · prompt text · schema JSON)
(`agents/utils.py`) — editing a prompt or a schema field invalidates the
relevant cache entries on its own, with no hand-maintained version number to
remember to bump. The two chains cannot collide: a different prompt and a
different schema produce a different key, so a `FilingNotes` entry can never be
served for an `Extracted` request or the reverse — and the screen, with a third
prompt and a third schema, collides with neither. Its first key component is not
a file hash but a hash of the exact text the model is shown (company name,
industry code, business purpose), since its input is a case and not a document.
Its entries live in `cache/llm/industry/`, gitignored like `parsed/` because they
quote the filings verbatim. `cache/llm/raw/` is written **before** the response is
validated against its schema, so a schema mismatch never costs the paid
response that produced it — it stays re-parseable offline once the schema is
fixed.

DART itself is free. Only `CORPCODE.xml` (3.6 MB, every company in Korea) is
cached to disk, because every other DART call keys on the 8-digit corp code it
provides. `REQUEST_DELAY = 1.0` throttles batch filing downloads — DART is a
public service on someone else's budget.

## 11. Configuration and conventions

`agents/agents_config.yml` holds `model`, `templates` (the whole-filing chain,
for PDFs), and `note_templates` (the 주석-only chain, for XML filings).
`note_templates` is deliberately silent about the statements — asking for numbers
that arrive from ACODE would invite a second, disagreeing answer for the same
line. `vision_model` and `prompts` are gone with the scan path.

**A case folder holds one form.** `case_input.json` is the whole of what a person
enters, validated by `CaseInput` on the way in. Field help text and variable
codes live on the model's `Field(...)` rather than in the form code, so
`ui/form.py` renders from the same object the pipeline validates against and the
two cannot drift.

`.env` supplies `DART_API_KEY` plus the model-provider keys. Only key *names*
belong in any documentation or displayed output — never a value.

Every module resolves its paths from `Path(__file__)`, so nothing depends on
the working directory the process happens to be launched from.
`FileRecord.path` is stored relative to `REPO_ROOT` and rejoined before
reading. Filenames are NFC-normalized on the way in, since the filesystem may
store NFD.

**A case folder names its own company.** `case_input.json` carries a
`corp_name` key alongside the loan request, read by `inventory.case_corp_name`
and resolved by `dart.case_dir_for`, so `fetch_filings` downloads a filing into
the folder `walk_inventory` will find it in rather than a side cache. The key is
read as a raw JSON key rather than through `CaseInput`, deliberately: routing a
download must work against a half-filled form, or a filing could not be fetched
until every unrelated field had already been entered. Two folders claiming one
company raises, for the same reason `resolve_corp` refuses to pick between name
matches.

The form is stored per case folder rather than keyed by 사업자등록번호, because
the BRN does not exist until DART resolves `corp_name`. A form cannot key its own
output on a value that only appears after the lookup the form triggers.

## 12. Running it

`agents/` uses relative imports, so `-m` is required — a plain file path would
put `agents/` on `sys.path` instead of the repo root.

```
uv run streamlit run ui/form.py         # fill in a case (free)
uv run python -m agents.processing_agent # form + filing -> CreditCase (cached; costs money on a miss)
uv run python -m agents.inventory       # walk + classify a case (free)
uv run python -m agents.dart            # DART lookup: profile + filing list (free)
uv run python -m agents.dart_xml        # parse a filing XML into prompt blocks (free)
uv run python -m agents.dart_financials # 재무제표 from ACODE, no model call (free)
uv run python -m eval.score             # invariants over saved runs (free)
uv run python -m agents.tools.ratios    # legacy ratios over saved runs (free)
uv run python -m agents.orchestrator    # full pipeline: case + L2 vars + L3 rating (costs money)
uv run python -m archived.retrieval     # build/query the policy index (costs money once)
```

## 13. Limits — what is not built

- **No decision.** The rating exists (§4, L3) but nothing consumes it: there is
  no approve/decline and no routing. `evaluate` still produces variables only,
  and the grade is fetched beside it rather than computed from it. Pricing is
  its own entry below.
- **No recommendation and no routing reason.** Stage 5's thresholds are built —
  `agents/tools/policy.py` reproduces 18 of the scenario set's 20
  `expected_flags` — but a flag is an observation. The stage also owes a
  recommendation and a routing reason, and both are decisions. Two flags are
  missing for want of variables rather than thresholds: `COVERAGE_SHORTFALL`
  needs a coverage ratio (V-26 over exposure) and `COLLATERAL_VALUE_DROP` needs
  the prior appraisal the fixture carries and the schema does not.
- **The thresholds are mostly not the bank's.** `policy_config.yaml` tags each
  value `bank`, `fixture` or `inferred`. Only the tenor caps are `bank`. Three
  suppression rules under `exclusions` were fitted to 13 cases and are questions,
  not policy.
- **No pricing.** V-28 `spread_bp` and V-29 `raroc` are manuscript variables
  this repo does not build — there is no L5, in code or in the contracts. Under
  INV-5 the spread belongs to the bank's pricing engine; E13, whether that
  engine is callable at all, is unanswered; and a curve invented here would be a
  pricing model with no owner, the same refusal §5 already makes for the CRS
  grade. The RAROC hurdle comparison goes with it, since E14 owns the rate.
- **No covenants, and no message contract to carry them.** The manuscript's
  M-03 bundles V-26, V-27, the R-30 hard-constraint results and
  `proposed_terms` — amount, spread, RAROC, covenants (E25) — into one
  RiskAssessment output. This repo builds the variables and organizes them by
  layer in `Derived`, not by emitting agent, so none of the four M-contracts
  exists as a shape. Covenants are not modelled at all.
- **No decision on a failed filter.** `agents/tools/filtering.py` and
  `agents/tools/industry.py` run the intake
  checks — V-03's tenor cap and the industry (업종) screen — and returns
  findings. `orchestrator` prints them. Nothing halts, routes, or records an
  override, so a working-capital term inside the 37–60 month justification band
  reports what would lift it, a `restricted` industry reports the exclusion it
  would trigger, and the pipeline carries on producing variables either way. The
  manuscript's R-10 knock-out series is not built.
- **A reduced advance rate is reported, not applied.** The bank's watch list
  permits its sectors "with elevated review and reduced advance rates". The
  reduction would change the recognition ratio (담보인정비율) that V-26
  multiplies by, and choosing a haircut is a decision, so the finding names the
  condition and `Derived.collateral` is computed as if it had not been imposed.
  A reader who assumes V-26 already accounts for it would be wrong, which is why
  the finding says so in as many words.
- **The industry screen is not a sanctions check.** The bank's restricted list
  names sanctioned entities and the prompt carries that wording, but nothing
  here fetches a designation list — there is none in the repo and no offline
  source for one. The model can only act on what the filing says, so a
  designated counterparty that does not announce itself passes. Screening
  properly needs a name and 사업자등록번호 lookup against a maintained list, and
  that is an integration, not a prompt.
- **"Any sector under an active reduction programme" is not screened either.**
  It is a bank-maintained, dated list rather than a property of the borrower.
  It belongs in `policy_config.yaml` (INV-4) with the date it was set; hard-coded
  or written into a prompt, an expired programme would go on excluding sectors
  invisibly.
- **The CRS is the one input that cannot be bought.** KED and NICE are
  commercial APIs; the CRS is internal to a bank, on a segregated network. Its
  response is typed onto the form as returned.
- **The policy corpus has no role in the grade.** Retrieval over
  `policy/` supplies overlay rules and clause citations for a rationale, not
  the rating — that question is settled, and `archived/retrieval.py` stays parked
  on its own terms.
- **V-30's extraction factor cannot tell an absent line from an unread one.**
  It counts populated `LineItem`s over total fields, so a filer whose statements
  genuinely omit a line is scored down for a correct reading. 에이유씨 prints
  분양미수금 rather than 매출채권 and has no 유동성장기부채, so Case2 scores 0.92
  while Case1 — read by a model out of a PDF — scores 1.00. The deterministic
  ACODE path therefore rates *below* the LLM path, which is backwards. On the
  XML path a null is reliable evidence of absence, since the ACODE simply is not
  in the filing; on the PDF path it is ambiguous. Distinguishing them needs a
  per-field "absent in source" signal that neither path emits today. This is the
  same class of problem `DerivedValue.cause` solves for L2/L4 abstentions, and
  it is unsolved for extraction.
- **Whether 계열 여신 overlaps the borrower's own is pinned by a field
  description, not enforced.** V-27 adds `exposure.existing_total` and
  `exposure.group_total`, which double-counts if the group figure already
  includes this borrower. The manuscript's own TBD-E07 leaves the definition
  open ("which system defines 'same group'?"), and this repo's seeded data makes
  the ambiguity visible — Case2's 계열 145bn sits *below* the borrower's own
  146.4bn, which is only coherent under the excluding reading. `group_total`'s
  description therefore states that it excludes the borrower, so the sum is
  correct by construction. Nothing checks it: a figure entered on the other
  convention overstates committed exposure and understates headroom, in the
  conservative direction, silently. A real exposure-system client would settle
  this at the source.
- **담보인정비율 is per-case form input, where INV-4 wants versioned config.**
  The manuscript is explicit — "All thresholds referenced by R-rules live in
  versioned config (`policy_config.yaml`), never in code" — and TBD-E11 leaves
  the ratio table unconfirmed by the banking expert. This build takes the ratios
  on the form instead, marked as a bank input and stamped
  `form:case_input.json#bank_policy` so they are never mistaken for the
  applicant's numbers or the 감정평가서's. INV-4 is satisfied in letter, since
  nothing is hardcoded, but not in spirit: two cases can apply different policy
  to the same 종류 and nothing flags it, and there is no version to cite in an
  audit. `policy_config.yaml` with a `confirmed` flag is the eventual home; the
  form fields would then become its override rather than its source. The
  same applies to `exposure.caps` (여신한도, TBD-E12), which arrives the same
  way — a 동일인 한도 is a share of the *bank's* 자기자본 under 은행법 제35조,
  so it belongs in versioned config beside the ratios, not on a case form.
- **Bureau, 납세, 감정평가액, 계열 여신, 과세표준, and the CRS rating are all
  typed in.** They are not fetched from anywhere, and nothing validates them
  against reality — a form is only as good as the person filling it. Each is a
  seam a real client would drop into: the values arrive on `CaseInput`, and a
  KED/NICE, 홈택스, or CRS client would replace those fields without touching
  anything downstream.
- **Nothing checks the form against the filing.** A 과세표준 five times the
  audited 매출액 produces a V-24 of 400% and no complaint; that has already
  happened once in this repo's own seed data. A plausibility check against
  `fin.statements` would catch it.
- **No completeness checklist.** It cannot be a flat list of required
  sections: keyword presence is not section presence (재무상태표 appears in a
  table of contents as well as on the actual statement page), and some
  section absences are themselves correct depending on accounting framework
  and company size (see `WORKLOG.md`, "Open design question — the checklist
  can't be a flat list").
- **`fin.vat_revenue` is typed in.** No 부가가치세과세표준증명원 is read; V-24 is
  computed against whatever 과세표준 the form carries.
- **The 주석 chain reads 담보 from every section, so a row is not an asset.**
  A 감사보고서 discloses the same pledge more than once — in 차입금, explaining
  what secures the borrowing, and again in 우발채무와 약정사항, listing collateral
  received. The `note_templates` prompt says "Read the table of 담보 the company
  *receives*, one entry per row" and scopes to no section, so both are harvested
  and `collateral[]` carries the same asset twice. Two rows of one 종류 therefore
  mean either two pledges or one pledge disclosed twice, and only the `page`
  locator separates them: the FY2023 에이유씨 filing prints 부동산 1,632,000천원
  and 4,068,000천원 in the *same* table (two real 근저당권), while the FY2024
  filing prints 부동산 4,068,000천원 twice with identical provider and note from
  `주석/7. 차입금` and `주석/10. 우발채무 및 약정사항` (one pledge, counted twice).
  Three of ten cached extractions carry a duplicated 종류. This is the failure
  `agents/dart_financials.py` guards against on the statements side — "A label
  match is scoped to one statement table" — which the 주석 chain has no guard
  for. Nothing currently sums collateral, and `process` reads only the newest
  filing, whose rows are distinct today, so the defect is latent rather than
  live; it fires when a filing with duplicate rows becomes newest, and anything
  that sums `appraised_value` inherits it. The fix is to scope the prompt to
  우발채무와 약정사항, which changes the prompt text and therefore the cache key,
  re-billing every `FilingNotes` entry — which is why it is recorded here rather
  than done.
- **The ACODE map is validated against one company.** Every field→ACODE pair in
  `agents/dart_financials.py` was observed in 에이유씨's three filings and is
  identical across all of them, but that is one filer and one accounting
  framework. `trade_receivables` and `current_portion_ltd` have no observed
  ACODE at all — 에이유씨 prints 분양미수금 rather than 매출채권 — and fall back
  to a label match scoped to the statement table. A second company's filings
  would be the first real test of both.
- **`industry_code` has no documented taxonomy, varies in width, and can be
  stale.** Widths of 3 to 5 digits are observed, so any rule keyed on 업종 must
  compare a prefix rather than the whole string, or it will silently miss every
  company whose code is narrower than the rule's table. The deeper problem is
  that the code is a registration record and not a description of the business:
  에이유씨 is registered `68211`, residential property management (주거용 부동산
  관리업), and its own 회사의 개요 says 부동산 분양대행업, 부동산개발 및 매매 —
  it develops and sells real estate, which is on the bank's watch list and which
  the code does not mention. The code is not wrong about 1993; it is wrong about
  the borrower. This is why `corp.business_purpose` exists and why the industry
  (업종) screen is given both inputs and reports which one decided.
- **No scan is read at all.** The vision path is deleted: `corp.reg_number`
  comes from DART, and 과세표준 comes from the form. A `business_registration`
  image in a case folder is now classified and ignored. A cross-check of a
  scanned BRN against DART's own `bizr_no` would have to be rebuilt.
- **There is no viewer.** `ui/form.py` puts a case in; nothing renders what
  comes out. `CreditCase`, `Derived`, and `Rating` are readable only as the JSON
  and terminal output of `agents.processing_agent` and `agents.orchestrator`.
- **`eval/runs/` and `eval/fixtures/` are frozen.** `eval/score.py` still reads
  them, but nothing writes them any more — `eval/run.py` was the only writer.
  The two JSON files there are a saved `Extracted` and a deliberately broken one,
  kept because `score.report` is the only thing that exercises the invariants
  outside the live path.
- **Nothing checks a filing against the case folder it sits in.** `case_dir_for`
  routes a *download* by `corp_name`, but a filing dropped into a folder by hand
  is never verified against that folder's company. `process` resolves the filer
  through DART from the form's `corp_name` independently, so a mismatch surfaces
  as a surprising BRN rather than as an error naming the real problem.

See `WORKLOG.md` for the full, dated risk register — this list is the subset
that is stable enough to commit.
