"""PDF text and table extraction, and the markdown rendering they feed.

Archived with the filing-extraction path. `processing_agent` used these to turn
a 감사보고서 PDF into prompt blocks; `dart_xml` mirrors `row_to_md` for the XML
side and imports it from here.

`table_to_md` carries a known bug, documented rather than fixed: a table spanning
a PDF page break loses a data row, because it assumes `table[0]` is a header. It
never affected DART XML filings, which carry a real `<THEAD>`.
"""

import pdfplumber
from pathlib import Path


def extract_pdf_text(file_path: str | Path) -> str:
    """Return every page's text from a PDF as one string."""
    text = ""
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                text += page_text + "\n"
    return text


def extract_pdf_pages(file_path: str | Path) -> list[dict]:
    """Return a PDF's text page by page as {page, text}, skipping empty pages."""
    pagen_text = []
    with pdfplumber.open(file_path) as pdf:
        for page_n, page in enumerate(pdf.pages, start=1):
            page_text = page.extract_text()
            if page_text:
                pagen_text.append({"page": page_n, "text": page_text})
    return pagen_text


def row_to_md(row: list[str | None]) -> str:
    """Render one table row as a pipe-delimited markdown line."""
    cells = [cell or "" for cell in row]
    line = " | ".join(cells)
    line = line.replace("\n", " ")
    line = f"| {line} |"
    return line


def table_to_md(table: list[list[str | None]]) -> str:
    """Render a table as markdown, raising if the rows disagree on column count."""
    #  header to the list
    lines = [row_to_md(table[0])]

    # count the cells and create seperator
    seperator = "|" + "---|" * len(table[0])
    lines.append(seperator)

    # change each row to md and append to list
    for row in table[1:]:
        md = row_to_md(row)
        lines.append(md)

    check = {line.count("|") for line in lines}
    if len(check) != 1:
        raise ValueError(f"column count mismatch: {check}")

    return "\n".join(lines)


def extract_pdf_tables(file_path: str | Path) -> list[dict]:
    """Return every table in a PDF as {page, table} with the table in markdown."""
    table_dict = []
    with pdfplumber.open(file_path) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            tables = page.extract_tables()

            for table in tables:
                entry = {"page": page_num, "table": table_to_md(table)}
                table_dict.append(entry)
    return table_dict


def entries_to_md(entries: list[dict], source: str) -> str:
    """Join table entries into one string, each headed by its source and page."""
    # `source` labels every block because page numbers restart at 1 in each
    # filing — page alone can't say which document a value came from.
    return "\n\n".join(
        f"source:{source} page:{entry['page']}\n{entry['table']}" for entry in entries
    )


def pages_to_md(pages: list[dict], source: str) -> str:
    """Join page texts into one string, each headed by its source and page."""
    return "\n\n".join(
        f"source:{source} page:{page['page']}\n{page['text']}" for page in pages
    )
