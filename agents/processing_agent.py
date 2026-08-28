"""Turn one applicant's form and filing into the credit-eval stage's input.

Not an intake agent any more: it no longer takes the input. `ui/form.py` does
that, and `Raw Files/CaseN/case_input.json` holds the result. This module
processes what the form and DART give it and hands a `CreditCase` to credit eval.

Three sources, kept distinct because the difference matters downstream:

- **The form** — application, bureau, 납세, 감정평가액, 계열 여신, 과세표준, and
  the CRS rating. Everything whose real source is a system this project cannot
  reach. Every number it supplies is stamped `source: form:case_input.json`.
- **DART** — 기업개황 for `corp.*`, and the 감사보고서 itself, both keyed off the
  company name the form carries. Free.
- **The filing** — 재무상태표 and 손익계산서 read from their own ACODE tags, free
  and deterministic; 주석 read by a model, because 담보 rows carry no account code
  and `ceo_personal_guarantee` is a fact stated in a sentence.

The 주석 chain is the only thing here that bills.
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
    CaseCorp,
    CaseExposure,
    CaseFinancials,
    Collateral,
    CreditCase,
    Exposure,
    Extracted,
    FilingNotes,
    LineItem,
    Rating,
    StatementSet,
    VatEntry,
    VatPeriod,
)
from .utils import (
    load_config,
    extract_pdf_pages,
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

# The borrowing lines that make up 기존 여신.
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
            whole filing, `note_templates` reads only its 주석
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


# The 주석 section, with the spacing a filing prints it with collapsed out.
NOTE_SECTION = "주석"


def note_blocks(record: FileRecord) -> tuple[str, str]:
    """The 주석 blocks of a filing, and nothing else.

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


def extract_filing_xml(record: FileRecord, config: dict | None = None) -> Extracted:
    """Extract one DART XML filing: statements from ACODE, 주석 from a model.

    The split is the whole point. Every number a ratio divides comes out of the
    filing's own account codes for free and cannot be misread; only 담보 and
    우발채무, which DART tags with no code at all, still cost anything.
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

    One 감사보고서 prints 당기 and 전기, so consecutive filings overlap by a year.
    Filings are applied oldest first so a later one — a 정정, or next year's
    report restating 전기 — supersedes the same year rather than being dropped.
    """
    by_fy: dict[int, StatementSet] = {}
    for report in sorted(reports, key=lambda r: r.filing_date):
        for statement in report.financials.statements:
            by_fy[statement.fy] = statement

    return [by_fy[fy] for fy in sorted(by_fy, reverse=True)[:years]]


def total_exposure(exposure: Exposure) -> LineItem | None:
    """기존 여신 총액, computed when the filing doesn't print one.

    No 감사보고서 prints a borrowings total, so `existing_total` arrives null and
    is summed here — the way ratios.py computes rather than asks.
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


def process(
    case_dir: Path, as_of: str | None = None, config: dict | None = None
) -> tuple[CreditCase, Rating]:
    """Build the credit-eval stage's input for one case, and its CRS rating.

    Args:
        case_dir: folder holding case_input.json and the applicant's filings.
        as_of: evaluation date, YYYY-MM-DD. Defaults to the form's own.
        config: optional config override, passed through to the 주석 chain.
    Returns:
        (case, rating). The rating rides alongside rather than on the case: it
        is an L3 output of the bank's own model, and `CreditCase` is the L1 input
        contract, which by its own docstring holds nothing that was computed or
        decided elsewhere.
    """
    form = load_case_input(case_dir)
    as_of = as_of or form.as_of

    # --- corp: DART, keyed off the name the form carries ----------------------
    # `resolve_corp` refuses to pick between several matches, so an ambiguous
    # name must be disambiguated on the form with an explicit corp_code.
    corp_code = form.corp_code or resolve_corp(form.corp_name).corp_code
    profile = fetch_company(corp_code)

    corp = CaseCorp(
        **profile.model_dump(),
        years_in_business=years_between(profile.established_date, as_of),
    )

    # --- the filing ----------------------------------------------------------
    records = [r for r in walk_inventory(case_dir) if r.type == "audit_report"]
    if not records:
        raise ValueError(f"no 감사보고서 in {case_dir}: nothing to build a case from")

    # One call per filing, not one for all of them. A case can hold several years
    # of filings, and asking a single call to keep four fiscal years straight
    # costs more and makes a mix-up a prompt regression. Merging afterwards on
    # `fy` is Python, which is free and testable.
    reports = [extract_filing([record], config) for record in records]
    newest = max(reports, key=lambda r: r.filing_date)

    statements = merge_statements(reports)
    newest_fy = statements[0].fy if statements else None

    # --- collateral: 주석 rows, form-supplied appraisals and bank ratios -------
    # Collateral is a 당기말 fact, so only the newest filing's rows apply.
    #
    # Both joins key on 종류 and broadcast onto every row of that class, which is
    # right for the ratio — 담보인정비율 is per-종류 by definition, so every
    # 부동산 row really does take the 부동산 ratio — and a known trap for the
    # appraisal, where one 감정평가서 figure lands on N rows. V-26 sums by 종류
    # rather than by row for exactly that reason; see ratios.recognized_value.
    appraisals = {item.kind: item.value for item in form.appraisals}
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
        # Case-wide, so no join: a 여신한도 constrains the borrower, not a row.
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
        guarantee=newest.guarantees,
        exposure=exposure,
    )
    return case, form.rating


if __name__ == "__main__":
    case, rating = process(REPO_ROOT / "Raw Files" / "Case2")
    print(case.model_dump_json(indent=2, exclude_none=False))
    print(f"\nCRS 차주등급 {rating.grade} · 부도확률 {rating.pd:.2%}")
