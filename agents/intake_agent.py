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
from .inventory import walk_inventory, FileRecord
from .schema import BizReg, Extracted
from .utils import (
    load_config,
    extract_pdf_pages,
    extract_pdf_tables,
    entries_to_md,
    pages_to_md,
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
LLM_CACHE_DIR = REPO_ROOT / "cache" / "llm"
RAW_CACHE_DIR = LLM_CACHE_DIR / "raw"
PARSED_CACHE_DIR = LLM_CACHE_DIR / "parsed"

config = load_config(CONFIG_PATH)

T = TypeVar("T", bound=BaseModel)


# Doc types that arrive as a scan → (schema, prompt key in agents_config.yml).
# Adding 납세증명서 or 등기부등본 later is one entry plus a model.
VISION_DOCS: dict[str, tuple[type[BaseModel], str]] = {
    "business_registration": (BizReg, "business_registration"),
}


def build_chain(config: dict, schema: type[T]):
    """
    Prompt | model, wired for structured output into `schema`.
    Args:
        config: config dict holding `model` and `templates`
        schema: Pydantic model the chain must fill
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
        [(t["role"], t["content"]) for t in config["templates"]],
        template_format="mustache",
    )

    return prompt | llm.with_structured_output(schema)


def extract_from_img(
    record: FileRecord,
    schema: type[T],
    template_key: str,
    config: dict | None = None,
) -> T:
    """
    Fill `schema` from a scanned document.
    1. Create hash-key from file.has, model, prompt, and schema.
    2. Find in the parsed cache with hask-key. If found, return.
    3. Get mime type and base64-encoded bytes from file's path.
    4. Create blocks according to mime type.
    5. Run the model. Raw Cached. If parsing error, raise. Parsed Cached.
    Args:
        record: FileRecord
        schema: Pydantic model to fill
        template_key: Key in agents_config.yml to use for prompt template
        config: Optional config dict to override defaults
    Returns:
        T filled with data from the document
    """
    # load model and prompts from config
    config = config or load_config(CONFIG_PATH)
    prompt_text = config["prompts"][template_key]
    model_config = config["vision_model"]

    # Check Parsed_Cache first. If we have a valid response, we're done.'
    key = cache_key(record.hash, model_config["identifier"], prompt_text, schema)
    cached = cache_read(PARSED_CACHE_DIR, key)
    if cached is not None:
        return schema.model_validate(cached)

    # Records store paths relative to REPO_ROOT, so rejoin before reading.
    path = REPO_ROOT / record.path
    # get mime type and base64-encoded bytes from file's path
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

    message = HumanMessage(content_blocks=[create_text_block(prompt_text), doc_block])
    response = llm.with_structured_output(schema, include_raw=True).invoke([message])

    # Persist before validating. A schema mismatch must not cost us the response
    # we already paid for — the raw is re-parseable offline once the model is fixed.
    cache_write(RAW_CACHE_DIR, key, response["raw"].model_dump(mode="json"))

    if response["parsing_error"] is not None:
        raise ValueError(
            f"structured output failed for {record.name}: {response['parsing_error']}"
        )

    parsed = response["parsed"]
    cache_write(PARSED_CACHE_DIR, key, parsed.model_dump(mode="json"))
    return parsed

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


def run_intake(records: list[FileRecord], config: dict | None = None) -> Extracted:
    """
    Take a list of FileRecords and extract data from them.
    Args:
        records: FileList
        config: config | None

    Returns:
        Extracted schema
    """
    config = config or load_config(CONFIG_PATH)

    chain = build_chain(config, Extracted)

    # Every block carries its own `source:<file> page:<n>` header, so a value
    # stays traceable to the document it was read from once files are merged.
    text_blocks = []
    table_blocks = []
    for record in records:
        pages_md, tables_md = extract_from_pdf(record, config)

        text_blocks.append(pages_md)
        table_blocks.append(tables_md)

    return chain.invoke(
        {"text_file": "\n\n".join(text_blocks), "tables": "\n\n".join(table_blocks)}
    )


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
