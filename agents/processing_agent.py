"""Turn one applicant's form and filing into the credit-eval stage's input.

Not an intake agent any more: it no longer takes the input. `ui/form.py` does
that, and `Raw Files/CaseN/case_input.json` holds the result. This module
processes what the form and DART give it and hands a `CreditCase` to credit eval.

Three sources, kept distinct because the difference matters downstream:

- **The form** — application, bureau, tax status (납세), appraised value
  (감정평가액), affiliate exposure (계열 여신), VAT tax base (과세표준), and the
  CRS rating. Everything whose real source is a system this project cannot
  reach. Every number it supplies is stamped `source: form:case_input.json`.
- **DART** — the company profile (기업개황) for `corp.*`, and the audit report
  (감사보고서) itself, both keyed off the company name the form carries. Free.
- **The filing** — the balance sheet (재무상태표) and income statement
  (손익계산서) read from their own ACODE tags, free and deterministic; the notes
  (주석) read by a model, because collateral (담보) rows carry no account code and
  `ceo_personal_guarantee` is a fact stated in a sentence.

The notes (주석) chain is the only thing here that bills.
"""

import json
import re
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.messages import HumanMessage
from langchain_core.messages.content import (
    create_file_block,
    create_image_block,
    create_text_block,
)
from pydantic import BaseModel
from typing import TypeVar

from eval.score import normalize

from .dart import fetch_company, resolve_corp
from .dart_financials import read_filing
from .dart_xml import blocks_to_md, parse_filing
from .inventory import FileRecord, load_case_input, walk_inventory
from .schema import (
    FORM_SOURCE,
    BalanceSheet,
    CaseCorp,
    CaseInput,
    CaseExposure,
    CaseFinancials,
    CaseGuarantee,
    Collateral,
    CreditCase,
    Exposure,
    Extracted,
    FilingNotes,
    Guarantee,
    IncomeStatement,
    LineItem,
    ManualYear,
    Rating,
    StatementSet,
    VatEntry,
    VatPeriod,
)
from .utils import (
    load_config,
    extract_pdf_pages,
    extract_pdf_text,
    extract_pdf_tables,
    entries_to_md,
    pages_to_md,
    cache_key,
    cache_read,
    cache_write,
)

load_dotenv()

# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
CONFIG_PATH = HERE / "agents_config.yml"

# Paid responses live here. Nothing in this directory is regenerable for free.
LLM_CACHE_DIR = REPO_ROOT / "cache" / "llm"
RAW_CACHE_DIR = LLM_CACHE_DIR / "raw"
PARSED_CACHE_DIR = LLM_CACHE_DIR / "parsed"

config = load_config(CONFIG_PATH)

T = TypeVar("T", bound=BaseModel)

# How many fiscal years the contract asks for.
YEARS = 3

# The borrowing lines that make up existing exposure (기존 여신).
EXPOSURE_PARTS = (
    "short_term_borrowings",
    "long_term_borrowings",
    "current_portion_ltd",
)

DAYS_PER_YEAR = 365.25


def build_chain(config: dict, schema: type[T], templates_key: str = "templates"):
    """
    Prompt | model, wired for structured output into `schema`.
    Args:
        config: config dict holding `model` and the named template list
        schema: Pydantic model the chain must fill
        templates_key: which chain in the config to build — `templates` reads a
            whole filing, `note_templates` reads only its notes (주석)
    Returns:
        A runnable chain returning `schema`
    """
    llm = init_chat_model(
        model=config["model"]["identifier"],
        model_provider=config["model"]["provider"],
        **config["model"].get("parameters", {}),
    )

    prompt = ChatPromptTemplate.from_messages(
        # load templates from the yaml file / need to restructure yaml file and loading template later
        [(t["role"], t["content"]) for t in config[templates_key]],
        template_format="mustache",
    )

    return prompt | llm.with_structured_output(schema)


def extract_from_pdf(record: FileRecord, config: dict | None = None) -> tuple[str, str]:
    """
    Extract data from a PDF file.
    Args:
        record: FileRecord class (name, path, kind, hash, type)
        config: config | None
    Returns:
        Extracted schema
    """

    # Records store paths relative to REPO_ROOT, so rejoin before reading.
    pdf = REPO_ROOT / record.path

    pages = extract_pdf_pages(pdf)
    if not pages:
        raise ValueError(f"no text layer extracted: file{pdf}")
    pages_md = pages_to_md(pages, record.name)

    tables = extract_pdf_tables(pdf)
    if not tables:
        raise ValueError(f"no tables extracted: file{pdf}")
    tables_md = entries_to_md(tables, record.name)

    return pages_md, tables_md


def extract_from_xml(record: FileRecord, config: dict | None = None) -> tuple[str, str]:
    """
    Read a DART filing's XML into the same block strings `extract_from_pdf` returns.
    Args:
        record: FileRecord class (name, path, kind, hash, type)
        config: config | None
    Returns:
        (text blocks, table blocks), each headed `source:<file> page:<locator>`
    """
    # Records store paths relative to REPO_ROOT, so rejoin before reading.
    blocks = parse_filing(REPO_ROOT / record.path)
    if not blocks:
        raise ValueError(f"no blocks parsed: file{record.path}")

    return blocks_to_md(blocks, record.name)


def extract_blocks(record: FileRecord, config: dict | None = None) -> tuple[str, str]:
    """Produce prompt blocks from a record, whichever representation it is."""
    if record.kind == "xml":
        return extract_from_xml(record, config)
    return extract_from_pdf(record, config)


# The notes (주석) section, with the spacing a filing prints it with collapsed
# out.
NOTE_SECTION = "주석"


def note_blocks(record: FileRecord) -> tuple[str, str]:
    """The notes (주석) blocks of a filing, and nothing else.

    Sending the whole filing would put the statements in front of the model
    again — the numbers it is no longer asked for, and no longer paid to read.
    """
    blocks = parse_filing(REPO_ROOT / record.path)
    notes = [
        b for b in blocks
        if re.sub(r"[\s　\xa0]+", "", b.locator).startswith(NOTE_SECTION)
    ]
    if not notes:
        raise ValueError(f"no 주석 section in {record.name}")

    return blocks_to_md(notes, record.name)


# The section a filing states its line of business in. A 감사보고서 heads it
# either way round and the numbering varies, so match on the words alone.
PURPOSE_SECTION = re.compile(r"(?:회사의\s*개요|일반\s*사항)")

# The sentence that actually names the business, so a whole section of
# shareholder tables and paid-in capital does not go to the screen as "purpose".
# Searched from just past the heading, never from the top of the document: a
# 감사보고서 says 영위 in its accounting policies too, and the first hit in page
# order is not the one that describes the company.
PURPOSE_SENTENCE = re.compile(r"[^.。]*(?:영위|사업\s*목적)[^.。]*[.。]")


def business_purpose(record: FileRecord) -> str | None:
    """The filing's own statement of what the company does — free, no model.

    This exists because DART's industry code (업종코드) is a registration record
    rather than a description. 에이유씨 is registered 68211, residential property
    management (주거용 부동산 관리업), and its own 회사의 개요 says 부동산개발 및
    매매 — real-estate development, which is on the bank's watch list and which
    the code does not mention. Screening the code alone would miss it.

    Read straight out of the document, never from a model: the sentence is
    printed in plain prose, and paying to be told what a regular expression can
    already see would be the same mistake `dart_financials` refuses to make with
    ACODE.

    Returns None when the filing has no such sentence. That is a fact about the
    filing, and `case_handling.screen_industry` reports it rather than guessing.
    """
    path = REPO_ROOT / record.path

    if record.kind == "xml":
        blocks = [
            b.content for b in parse_filing(path)
            if b.kind == "text" and PURPOSE_SECTION.search(b.locator)
        ]
        text = "\n".join(blocks)
    else:
        text = extract_pdf_text(path)

    # Collapse the line breaks the document printed before matching. A PDF wraps
    # this sentence across two or three lines, and a pattern that stopped at a
    # newline would find nothing in Case1 while working perfectly on the XML.
    # `confidence.industry_confidence` squashes whitespace on both sides before
    # comparing, so normalizing here cannot fail an honest quote.
    text = " ".join(text.split())

    heading = PURPOSE_SECTION.search(text)
    if heading is None:
        return None
    match = PURPOSE_SENTENCE.search(text, heading.end())
    if match is None:
        return None
    return match.group(0).strip()


def extract_filing_xml(record: FileRecord, config: dict | None = None) -> Extracted:
    """Extract one DART XML filing: statements from ACODE, notes (주석) from a
    model.

    The split is the whole point. Every number a ratio divides comes out of the
    filing's own account codes for free and cannot be misread; only collateral
    (담보) and contingent liabilities (우발채무), which DART tags with no code at
    all, still cost anything.
    """
    config = config or load_config(CONFIG_PATH)

    # Free, offline, and not cached — re-parsing costs nothing.
    facts = read_filing(REPO_ROOT / record.path)

    # Its own cache line: a different prompt and a different schema from the
    # whole-filing chain, so it can never collide with an entry paid for that.
    prompt_text = json.dumps(
        config["note_templates"], sort_keys=True, ensure_ascii=False
    )
    key = cache_key(record.hash, config["model"]["identifier"], prompt_text, FilingNotes)

    cached = cache_read(PARSED_CACHE_DIR, key)
    if cached is not None:
        notes = FilingNotes.model_validate(cached)
    else:
        text_md, tables_md = note_blocks(record)
        chain = build_chain(config, FilingNotes, "note_templates")
        notes = chain.invoke({"text_file": text_md, "tables": tables_md})
        cache_write(PARSED_CACHE_DIR, key, notes.model_dump(mode="json"))

    return Extracted(
        corp_name=facts.corp_name,
        filing_date=facts.filing_date,
        financials=facts.financials,
        guarantees=notes.guarantees,
        exposure=facts.exposure,
        collateral=notes.collateral,
    )


def extract_filing(records: list[FileRecord], config: dict | None = None) -> Extracted:
    """
    Take a list of FileRecords and extract data from them.
    Args:
        records: FileList
        config: config | None

    Returns:
        Extracted schema
    """
    config = config or load_config(CONFIG_PATH)

    # A DART XML filing carries its own account codes, so its statements are read
    # rather than inferred and never reach a model. Dispatch before the chain is
    # built — this is the branch that stops the money.
    if len(records) == 1 and records[0].kind == "xml":
        return extract_filing_xml(records[0], config)

    # This is the most expensive call in the pipeline, so it is cached on the
    # same terms as the vision path. `cache_key` keys on one file hash, and a
    # filing set is several — a sorted join makes the set itself the identity, so
    # the same documents in any order hit the same entry.
    records_hash = "\0".join(sorted(r.hash for r in records))
    prompt_text = json.dumps(config["templates"], sort_keys=True, ensure_ascii=False)
    key = cache_key(records_hash, config["model"]["identifier"], prompt_text, Extracted)

    cached = cache_read(PARSED_CACHE_DIR, key)
    if cached is not None:
        return Extracted.model_validate(cached)

    chain = build_chain(config, Extracted)

    # Every block carries its own `source:<file> page:<n>` header, so a value
    # stays traceable to the document it was read from once files are merged.
    text_blocks = []
    table_blocks = []
    for record in records:
        pages_md, tables_md = extract_blocks(record, config)

        text_blocks.append(pages_md)
        table_blocks.append(tables_md)

    response = chain.invoke(
        {"text_file": "\n\n".join(text_blocks), "tables": "\n\n".join(table_blocks)}
    )

    cache_write(PARSED_CACHE_DIR, key, response.model_dump(mode="json"))
    return response


def _from_form(value: int, fy: int | None) -> LineItem:
    """Wrap a form-supplied amount as a LineItem that says where it came from.

    `source` names the form rather than a document, so a typed number can never
    be mistaken for one read off a filing. Same reasoning the fixtures used
    before the form replaced them.
    """
    return LineItem(value=value, unit="원", source=FORM_SOURCE, page="-", fy=fy)


def _guarantee(form: CaseInput, fy: int | None) -> CaseGuarantee | None:
    """The application's guarantee letter (보증서) as a case-level guarantee.

    One row, because a letter guarantees one thing. `total` repeats the amount
    rather than being left null: `GuaranteeLetter.total` is the 합계 of the 주석
    table, and a single-row table's 합계 is that row.

    Returns None when no letter is attached, which is not the same as a letter
    for zero — C-2026-000303 in the fixture set is an unverified letter whose
    recognized value is 0, and that is a letter that exists.
    """
    letter = form.guarantee_letter
    if letter is None:
        return None

    return CaseGuarantee(
        guarantees=[
            Guarantee(
                provider=letter.issuer,
                kind=letter.kind,
                # The lender the guarantee runs to. Unknown here: the form names
                # the issuer, and which bank the letter is made out to is on the
                # 보증서 itself, which nothing reads.
                beneficiary=None,
                amount=_from_form(letter.amount, fy),
            )
        ],
        total=_from_form(letter.amount, fy),
        # Both are 주석 facts about the 대표이사, and a 보증기관 letter says
        # nothing either way. False would assert there is no personal guarantee.
        ceo_personal_guarantee=False,
        ceo_collateral=False,
        note=letter.letter_id,
        letter_verified=letter.verified,
        coverage_ratio=letter.coverage_ratio,
    )


def years_between(start: str, end: str) -> float:
    """Years elapsed between two YYYY-MM-DD dates, to two decimals."""
    delta = date.fromisoformat(end) - date.fromisoformat(start)
    return round(delta.days / DAYS_PER_YEAR, 2)


def vat_periods(entries: list[VatEntry], years: int = YEARS) -> list[VatPeriod]:
    """부가세 신고매출 for the most recent `years` fiscal years, newest first."""
    keep = sorted({entry.fy for entry in entries}, reverse=True)[:years]
    return [
        VatPeriod(fy=entry.fy, revenue=_from_form(entry.revenue, entry.fy))
        for entry in sorted(entries, key=lambda e: e.fy, reverse=True)
        if entry.fy in keep
    ]


def merge_statements(reports: list[Extracted], years: int = YEARS) -> list[StatementSet]:
    """Merge every filing's statements on `fy`, newest year first.

    One audit report (감사보고서) prints the current period (당기) and the prior
    one (전기), so consecutive filings overlap by a year. Filings are applied
    oldest first so a later one — an amendment (정정), or next year's report
    restating the prior period — supersedes the same year rather than being
    dropped.
    """
    by_fy: dict[int, StatementSet] = {}
    for report in sorted(reports, key=lambda r: r.filing_date):
        for statement in report.financials.statements:
            by_fy[statement.fy] = statement

    return [by_fy[fy] for fy in sorted(by_fy, reverse=True)[:years]]


def total_exposure(exposure: Exposure) -> LineItem | None:
    """Total existing exposure (기존 여신 총액), computed when the filing does
    not print one.

    No audit report (감사보고서) prints a borrowings total, so `existing_total`
    arrives null and is summed here — the way ratios.py computes rather than
    asks.
    """
    if exposure.existing_total is not None:
        return exposure.existing_total

    present = {
        key: item.model_dump()
        for key in EXPOSURE_PARTS
        if (item := getattr(exposure, key)) is not None
    }
    if not present:
        return None

    # normalize scales 천원/백만원 into 원, so mixed units are fine. An
    # unrecognised unit is not: it would drop a component and understate the
    # total, which is worse than abstaining.
    values, problems = normalize(present)
    if problems or len(values) != len(present):
        return None

    sources = sorted({item["source"] for item in present.values()})
    fy = next(iter(present.values()))["fy"]
    return LineItem(
        value=sum(values.values()),
        unit="원",
        source=f"derived:{'+'.join(sources)}",
        page="-",
        fy=fy,
    )


def from_no_filing(form: CaseInput, as_of: str) -> tuple[CreditCase, Rating]:
    """Build a case from the form alone, for an applicant with no filing.

    The ordinary path resolves `corp_name` against DART and reads the statements
    off a 감사보고서's own ACODE tags. Neither exists for a fictional applicant or
    a scenario fixture, so `CaseInput.no_filing` carries what they would have
    supplied and this builds the same `CreditCase` from it.

    Everything here is typed, so everything here goes through `_from_form`: the
    resulting `LineItem`s name the form as their source and can never claim a
    page of a document that was never read. That is the one rule this path must
    not bend — a case assembled from a form and one assembled from a filing are
    indistinguishable downstream, and provenance is what tells them apart.

    Three things are structurally absent rather than missing. There is no
    guarantee (지급보증): a 지급보증서 is a document, and there is none. There are
    no 설정금액 on the collateral rows for the same reason — the form carries an
    appraisal (감정평가액), not a registration. And the borrowing lines behind
    V-17 are not broken out: the form states the total, so the parts it was
    summed from are unknown rather than zero.
    """
    nf = form.no_filing
    newest_fy = max((year.fy for year in nf.statements), default=None)

    corp = CaseCorp(
        corp_code=form.corp_code,
        corp_name=form.corp_name,
        reg_number=nf.reg_number,
        industry_code=nf.industry_code,
        years_in_business=nf.years_in_business,
        business_purpose=nf.business_purpose,
    )

    def line(value: int | None, fy: int) -> LineItem | None:
        return _from_form(value, fy) if value is not None else None

    def block(model: type[T], year: ManualYear) -> T:
        """One statement block with every line stated, most of them null.

        `BalanceSheet` and `IncomeStatement` make every field required-but-
        nullable on purpose — "populated or explicitly None, never skipped" — so
        the absent lines have to be written out rather than defaulted. Built from
        `model_fields` instead of listed by hand: a line added to either contract
        then arrives here as an explicit None, which is the truth for a case with
        no filing, rather than as a crash.
        """
        typed = year.model_dump()
        return model(**{
            name: line(typed.get(name), year.fy) for name in model.model_fields
        })

    statements = [
        StatementSet(
            fy=year.fy,
            balance_sheet=block(BalanceSheet, year),
            income_statement=block(IncomeStatement, year),
        )
        for year in sorted(nf.statements, key=lambda y: y.fy, reverse=True)
    ]

    # Straight from the form's own appraisal table, with no 주석 rows to join
    # against. The recognition ratio (담보인정비율) joins on the collateral type
    # (종류) exactly as it does on the filing path.
    ratios = {item.kind: item.ratio for item in form.recognition_ratios}
    collateral = [
        Collateral(
            kind=item.kind,
            provider=None,
            registered_amount=None,
            note=None,
            appraised_value=_from_form(item.value, newest_fy),
            recognition_ratio=ratios.get(item.kind),
            senior_liens=item.senior_liens,
        )
        for item in form.appraisals
    ]

    exposure = CaseExposure(
        short_term_borrowings=None,
        long_term_borrowings=None,
        current_portion_ltd=None,
        existing_total=line(nf.existing_total, newest_fy),
        group_total=line(form.group_total, newest_fy),
        caps=form.caps,
    )

    case = CreditCase(
        as_of=as_of,
        application=form.application,
        corp=corp,
        fin=CaseFinancials(
            statements=statements, vat_revenue=vat_periods(form.vat_revenue)
        ),
        cb=form.cb,
        tax=form.tax,
        collateral=collateral,
        guarantee=_guarantee(form, newest_fy),
        exposure=exposure,
    )
    return case, form.rating


def process(
    case_dir: Path, as_of: str | None = None, config: dict | None = None
) -> tuple[CreditCase, Rating]:
    """Build the credit-eval stage's input for one case, and its CRS rating.

    Args:
        case_dir: folder holding case_input.json and the applicant's filings.
        as_of: evaluation date, YYYY-MM-DD. Defaults to the form's own.
        config: optional config override, passed through to the notes (주석)
            chain.
    Returns:
        (case, rating). The rating rides alongside rather than on the case: it
        is an L3 output of the bank's own model, and `CreditCase` is the L1 input
        contract, which by its own docstring holds nothing that was computed or
        decided elsewhere.
    """
    form = load_case_input(case_dir)
    as_of = as_of or form.as_of

    # Before DART is touched: with no company to resolve there is nothing to
    # look up, and the lookup would fail on a fictional name rather than on
    # anything informative.
    if form.no_filing is not None:
        return from_no_filing(form, as_of)

    # --- corp: DART, keyed off the name the form carries ----------------------
    # `resolve_corp` refuses to pick between several matches, so an ambiguous
    # name must be disambiguated on the form with an explicit corp_code.
    corp_code = form.corp_code or resolve_corp(form.corp_name).corp_code
    profile = fetch_company(corp_code)

    # --- the filing ----------------------------------------------------------
    records = [r for r in walk_inventory(case_dir) if r.type == "audit_report"]
    if not records:
        raise ValueError(f"no 감사보고서 in {case_dir}: nothing to build a case from")

    # One call per filing, not one for all of them. A case can hold several years
    # of filings, and asking a single call to keep four fiscal years straight
    # costs more and makes a mix-up a prompt regression. Merging afterwards on
    # `fy` is Python, which is free and testable.
    reports = [extract_filing([record], config) for record in records]
    newest_index = max(range(len(reports)), key=lambda i: reports[i].filing_date)
    newest = reports[newest_index]

    # Only the newest filing's business purpose, for the same reason only its
    # collateral rows apply: it is a statement about now. 에이유씨's FY2023 and
    # FY2024 reports say 부동산매매 및 임대업 and its FY2025 one says 부동산개발
    # 및 매매 — the company took up development, and an older filing would screen
    # the business it used to be.
    corp = CaseCorp(
        **profile.model_dump(),
        years_in_business=years_between(profile.established_date, as_of),
        business_purpose=business_purpose(records[newest_index]),
    )

    statements = merge_statements(reports)
    newest_fy = statements[0].fy if statements else None

    # --- collateral: notes (주석) rows, form appraisals and bank ratios -------
    # Collateral is a period-end (당기말) fact, so only the newest filing's rows
    # apply.
    #
    # Both joins key on the collateral type (종류) and broadcast onto every row
    # of that class, which is right for the ratio — a recognition ratio
    # (담보인정비율) is per-type by definition, so every real-estate (부동산) row
    # really does take the real-estate ratio — and a known trap for the
    # appraisal, where one appraisal report (감정평가서) figure lands on N rows.
    # V-26 sums by type rather than by row for exactly that reason; see
    # ratios.recognized_value.
    appraisals = {item.kind: item.value for item in form.appraisals}
    liens = {item.kind: item.senior_liens for item in form.appraisals}
    ratios = {item.kind: item.ratio for item in form.recognition_ratios}
    collateral = [
        Collateral(
            **item.model_dump(),
            appraised_value=(
                _from_form(appraisals[item.kind], newest_fy)
                if item.kind in appraisals
                else None
            ),
            recognition_ratio=ratios.get(item.kind),
            senior_liens=liens.get(item.kind, 0),
        )
        for item in newest.collateral
    ]

    # --- exposure ------------------------------------------------------------
    exposure = CaseExposure(
        **{
            **newest.exposure.model_dump(),
            "existing_total": total_exposure(newest.exposure),
        },
        group_total=(
            _from_form(form.group_total, newest_fy)
            if form.group_total is not None
            else None
        ),
        # Case-wide, so no join: a lending limit (여신한도) constrains the
        # borrower, not a row.
        caps=form.caps,
    )

    case = CreditCase(
        as_of=as_of,
        application=form.application,
        corp=corp,
        fin=CaseFinancials(
            statements=statements, vat_revenue=vat_periods(form.vat_revenue)
        ),
        cb=form.cb,
        tax=form.tax,
        collateral=collateral,
        # A 보증서 on the application wins over the 주석's own guarantee note.
        # They are not the same object and must not be summed: the note lists
        # what the company already held at period end, the letter backs the loan
        # being asked for, and adding them would double-count a guarantor that
        # appears in both. Falling back to the note keeps the filing path
        # unchanged for a case with no letter attached.
        guarantee=(
            _guarantee(form, newest_fy)
            or (
                CaseGuarantee.model_validate(newest.guarantees.model_dump())
                if newest.guarantees is not None
                else None
            )
        ),
        exposure=exposure,
    )
    return case, form.rating


if __name__ == "__main__":
    case, rating = process(REPO_ROOT / "Raw Files" / "Case2")
    print(case.model_dump_json(indent=2, exclude_none=False))
    print(f"\nCRS 차주등급 {rating.grade} · 부도확률 {rating.pd:.2%}")
