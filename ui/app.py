"""Streamlit viewer for SENTINEL intake runs.

Demo mode only: renders cached JSON from eval/runs and eval/fixtures next to the
source page. It never calls the model, so it costs nothing and needs no API key.
"""

import io
import json
import sys
from pathlib import Path

import pdfplumber
import streamlit as st

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
sys.path.insert(0, str(REPO_ROOT))

from eval.score import check  # noqa: E402

RAW_DIR = REPO_ROOT / "Raw Files"
RUN_DIRS = [REPO_ROOT / "eval" / "runs", REPO_ROOT / "eval" / "fixtures"]

# The model reports the printed footer number; pdfplumber indexes from the
# physical first page. On the 이앤케이 filing they differ by exactly one.
PAGE_OFFSET = 1

LABELS = {
    "total_assets": "자산총계",
    "current_assets": "유동자산",
    "noncurrent_assets": "비유동자산",
    "total_liabilities": "부채총계",
    "current_liabilities": "유동부채",
    "noncurrent_liabilities": "비유동부채",
    "total_equity": "자본총계",
    "cash": "현금및현금성자산",
    "trade_receivables": "매출채권",
    "inventory": "재고자산",
    "short_term_borrowings": "단기차입금",
    "trade_payables": "매입채무",
}

BADGE = {"pass": "✅", "fail": "❌", "skip": "⚠️"}


def find_runs() -> dict[str, Path]:
    """Every cached run on disk, labelled by folder so fixtures are obvious."""
    runs = {}
    for directory in RUN_DIRS:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            runs[f"{directory.name}/{path.stem}"] = path
    return runs


@st.cache_data
def load_run(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def find_pdf(doc_key: str) -> Path | None:
    """Locate the source PDF by filename.

    Fragile by design: the run JSON records no provenance, so the stem is all we
    have to go on. Recording the source path at extraction time would fix this.
    """
    candidate = RAW_DIR / f"{doc_key}.pdf"
    return candidate if candidate.is_file() else None


@st.cache_data
def page_count(pdf_path: Path) -> int:
    with pdfplumber.open(pdf_path) as pdf:
        return len(pdf.pages)


@st.cache_data
def render_page(pdf_path: Path, index: int, dpi: int = 120) -> bytes:
    """Rasterise one 1-based page. Cached — re-rendering on every rerun is slow."""
    with pdfplumber.open(pdf_path) as pdf:
        image = pdf.pages[index - 1].to_image(resolution=dpi).original
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def cited_pages(balance_sheet: dict, n_pages: int) -> list[int]:
    """Distinct pdfplumber indexes cited by the balance sheet, in order."""
    pages = []
    for item in balance_sheet.values():
        if item is None:
            continue
        try:
            index = int(item["page"]) + PAGE_OFFSET
        except (TypeError, ValueError):
            continue
        if 1 <= index <= n_pages and index not in pages:
            pages.append(index)
    return sorted(pages)


def money(item: dict | None) -> str:
    if item is None:
        return "—"
    return f"{item['value']:,}"


st.set_page_config(page_title="SENTINEL — intake viewer", layout="wide")

runs = find_runs()
if not runs:
    st.error("No cached runs found. Run `uv run python eval/run.py` first.")
    st.stop()

st.sidebar.title("SENTINEL")
choice = st.sidebar.selectbox("Cached run", list(runs))
dpi = st.sidebar.select_slider("Page quality", [80, 120, 160, 220], value=120)
st.sidebar.caption("Demo mode — reads saved JSON only. No API key, no cost.")

run_path = runs[choice]
data = load_run(run_path)
doc_key = run_path.stem
header = data["header"]
entity = data["entity_info"]
balance_sheet = data["balance_sheet"]

st.title(entity["corp_name"])
st.caption(f"{header['doc_type']} · filed {header['filing_date']} · `{run_path.name}`")

left, right = st.columns([3, 2], gap="large")

with left:
    st.subheader("Filing")
    fields = {
        "Document type": header["doc_type"],
        "Amendment": "Yes" if header["is_amendment"] else "No",
        "Filing date": header["filing_date"],
        "Original filing": header["original_filing_date"] or "—",
        "Reason": header["amendment_reason"] or "—",
        "CEO": entity["ceo"],
        "Established": entity["established_date"],
        "Address": entity["address"],
        "Phone": entity["phone"],
    }
    st.table([{"Field": k, "Value": v} for k, v in fields.items()])

    st.subheader("Balance sheet")
    rows = [
        {
            "Field": key,
            "과목": LABELS.get(key, ""),
            "Value": money(item),
            "Unit": item["unit"] if item else "—",
            "Page": item["page"] if item else "—",
            # Every column stays str: Arrow can't type a mixed int/str column,
            # and `fy` is nullable even when the line item is present.
            "FY": str(item["fy"]) if item and item["fy"] is not None else "—",
        }
        for key, item in balance_sheet.items()
    ]
    st.dataframe(rows, width="stretch", hide_index=True)

    st.subheader("Invariants")
    results = check(balance_sheet)
    failed = sum(1 for r in results if r.status == "fail")
    skipped = sum(1 for r in results if r.status == "skip")
    a, b, c = st.columns(3)
    a.metric("Checks", len(results))
    b.metric("Failed", failed)
    c.metric("Unevaluable", skipped)

    for r in results:
        detail = f" — {r.detail}" if r.detail else ""
        st.markdown(f"{BADGE.get(r.status, '•')} **{r.name}**{detail}")

with right:
    st.subheader("Source")
    pdf_path = find_pdf(doc_key)
    if pdf_path is None:
        st.info(
            f"No PDF named `{doc_key}.pdf` in `Raw Files/`.\n\n"
            "The run JSON records no source path, so the viewer can only guess "
            "from the filename. Fixtures won't resolve."
        )
    else:
        total = page_count(pdf_path)
        cited = cited_pages(balance_sheet, total)
        default = cited[0] if cited else 1
        if cited:
            st.caption(
                "Balance sheet cites pdfplumber "
                f"{'pages' if len(cited) > 1 else 'page'} {', '.join(map(str, cited))} "
                f"(printed {', '.join(str(p - PAGE_OFFSET) for p in cited)})."
            )
        index = st.number_input(
            f"Page (1–{total})", min_value=1, max_value=total, value=default, step=1
        )
        st.image(render_page(pdf_path, int(index), dpi), width="stretch")

with st.expander("Raw extraction JSON"):
    st.json(data)
