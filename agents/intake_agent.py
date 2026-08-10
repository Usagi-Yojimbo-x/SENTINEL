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
from typing import Literal, TypeVar
from .inventory import walk_inventory, classify_file, FileRecord
from .utils import (
    load_config,
    extract_pdf_text,
    extract_pdf_tables,
    entries_to_md,
    file_to_b64,
    mime_for,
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
CACHE_DIR = REPO_ROOT / "cache" / "llm"
RAW_CACHE_DIR = CACHE_DIR / "raw"

config = load_config(CONFIG_PATH)

T = TypeVar("T", bound=BaseModel)

# --- Extraction schema -------------------------------------------------------
class EntityInfo(BaseModel):
    corp_name: str
    established_date: str
    ceo: str
    address: str
    phone: str


class Header(BaseModel):
    doc_type: str
    is_amendment: bool
    filing_date: str
    original_filing_date: str | None
    amendment_reason: str | None


class BizReg(BaseModel):
    brn: str | None                                            # 등록번호
    tax_type: Literal["individual", "corporation"] | None      # 과세유형
    company_name: str | None                                   # 상호
    representative: str | None                                 # 성명
    business_start_date: str | None                            # 개업연월일
    address: str | None                                        # 사업장 소재지
    business_type: list[str] | None                            # 업태
    business_item: list[str] | None                            # 종목


class LineItem(BaseModel):
    value: int
    unit: str
    page: str
    fy: int | None

class BalanceSheet(BaseModel):
    total_assets: LineItem | None           # 자산총계
    current_assets: LineItem | None         # 유동자산
    noncurrent_assets: LineItem | None      # 비유동자산
    total_liabilities: LineItem | None      # 부채총계
    current_liabilities: LineItem | None    # 유동부채
    noncurrent_liabilities: LineItem | None # 비유동부채
    total_equity: LineItem | None           # 자본총계
    cash: LineItem | None                   # 현금및현금성자산
    trade_receivables: LineItem | None      # 매출채권
    inventory: LineItem | None              # 재고자산
    short_term_borrowings: LineItem | None  # 단기차입금
    trade_payables: LineItem | None

class Extracted(BaseModel):
    header: Header
    entity_info: EntityInfo
    balance_sheet: BalanceSheet

# Doc types that arrive as a scan → (schema, prompt key in agents_config.yml).
# Adding 납세증명서 or 등기부등본 later is one entry plus a model.
VISION_DOCS: dict[str, tuple[type[BaseModel], str]] = {
    "business_registration": (BizReg, "business_registration"),
}


def extract_from_img(
    record: FileRecord,
    schema: type[T],
    template_key: str,
    config: dict | None = None,
) -> T:
    """Fill `schema` from a scanned document. Knows nothing about any doc type."""
    config = config or load_config(CONFIG_PATH)
    prompt_text = config["prompts"][template_key]
    model_config = config["vision_model"]

    key = cache_key(record.hash, model_config["identifier"], prompt_text, schema)
    cached = cache_read(CACHE_DIR, key)
    if cached is not None:
        return schema.model_validate(cached)

    # Records store paths relative to REPO_ROOT, so rejoin before reading.
    path = REPO_ROOT / record.path
    mime = mime_for(path)
    b64 = file_to_b64(path)

    # A scanned PDF has no text layer, so it goes to the model as a document
    # rather than through pdfplumber. Anthropic and Gemini both rasterize it.
    if mime == "application/pdf":
        doc_block = create_file_block(base64=b64, mime_type=mime)
    else:
        doc_block = create_image_block(base64=b64, mime_type=mime)

    llm = init_chat_model(
        model=model_config["identifier"],
        model_provider=model_config["provider"],
        **model_config.get("parameters", {}),
    )

    message = HumanMessage(
        content_blocks=[create_text_block(prompt_text), doc_block]
    )
    response = llm.with_structured_output(schema, include_raw=True).invoke([message])

    # Persist before validating. A schema mismatch must not cost us the response
    # we already paid for — the raw is re-parseable offline once the model is fixed.
    cache_write(RAW_CACHE_DIR, key, response["raw"].model_dump(mode="json"))

    if response["parsing_error"] is not None:
        raise ValueError(
            f"structured output failed for {record.name}: {response['parsing_error']}"
        )

    parsed = response["parsed"]
    cache_write(CACHE_DIR, key, parsed.model_dump(mode="json"))
    return parsed


def run_intake(records: list[FileRecord], config: dict | None = None) -> Extracted:
    config = config or load_config(CONFIG_PATH)

    llm = init_chat_model(
        model=config["model"]["identifier"],
        model_provider=config["model"]["provider"],
        **config["model"].get("parameters", {}),
    )

    prompt = ChatPromptTemplate.from_messages(
        # load templates from the yaml file / need to restructure yaml file and loading template later
        [(t["role"], t["content"]) for t in config["templates"]],
        template_format="mustache",
    )

    chain = prompt | llm.with_structured_output(Extracted)

    # it doesnt know which file they come from anymore/ leave at this for now
    text_file = ""
    tables_str = ""
    for record in records:
        pdf = REPO_ROOT / record.path
        text_file += extract_pdf_text(pdf)
        if not text_file.strip():
            raise ValueError(f"no text layer extracted: file{pdf}")

        tables = extract_pdf_tables(pdf)
        tables_str += entries_to_md(tables)
        if not tables_str:
            raise ValueError(f"no tables extracted: file{pdf}")

    return chain.invoke({"text_file": text_file, "tables": tables_str})


def run_case(case_dir: Path, config: dict | None = None) -> dict[str, BaseModel]:
    """Walk one applicant's folder and extract every document it holds."""
    config = config or load_config(CONFIG_PATH)
    records = walk_inventory(case_dir)

    results: dict[str, BaseModel] = {}

    # 감사보고서 goes through pdfplumber: many pages of text and tables, and the
    # schema spans the whole filing rather than any single page.
    audit_reports = [r for r in records if r.type == "audit_report"]
    if audit_reports:
        results["audit_report"] = run_intake(audit_reports, config)

    # Everything else is a one-page scan, so it goes to the vision model. The
    # schema and prompt come from the doc type, not from this function.
    for record in records:
        if record.type not in VISION_DOCS:
            continue
        schema, template_key = VISION_DOCS[record.type]
        results[record.type] = extract_from_img(record, schema, template_key, config)

    return results


if __name__ == "__main__":
    case = REPO_ROOT / "Raw Files" / "Case1"
    for doc_type, result in run_case(case).items():
        print(f"--- {doc_type} ---")
        print(result.model_dump_json(indent=2, exclude_none=False))

