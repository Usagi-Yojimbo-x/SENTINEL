from importlib.metadata import files
from pathlib import Path
from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.prompts import ChatPromptTemplate
from pydantic import BaseModel
from .utils import load_config, extract_pdf_text, extract_pdf_tables, entries_to_md
load_dotenv()

# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
CONFIG_PATH = HERE / "agents_config.yml"

config = load_config(CONFIG_PATH)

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


def run_intake(file_path: str | Path, config: dict | None = None) -> Extracted:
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
    for pdf in sorted(file_path.glob("*.pdf")):
        text_file += extract_pdf_text(file_path)

        tables = extract_pdf_tables(file_path)
        tables_str += entries_to_md(tables)

    return chain.invoke({"text_file": text_file, "tables": tables_str})


if __name__ == "__main__":
    case = REPO_ROOT / "Raw Files" / "Case1"
    result = run_intake(case)
    print(result.model_dump_json(indent=2, exclude_none=False))

