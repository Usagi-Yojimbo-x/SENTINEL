import yaml
from pathlib import Path
import pdfplumber


def load_config(path: Path) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def extract_pdf_text(file_path: str | Path) -> str:
    text = ""
    with pdfplumber.open(file_path) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                text += page_text + "\n"
    return text

def extract_pdf_pages(file_path: str | Path) -> list[dict]:
    pagen_text = []
    with pdfplumber.open(file_path) as pdf:
        for page_n, page in enumerate(pdf.pages, start=1):
            page_text = page.extract_text()
            if page_text:
               pagen_text.append({"page": page_n, "text": page_text})
    return pagen_text

def row_to_md(row: list[str | None]) -> str:
    cells = [cell or "" for cell in row]
    line = " | ".join(cells)
    line = line.replace("\n", " ")
    line = f"| {line} |"
    return line

def table_to_md(table: list[list[str | None]]) -> str:
    #  header to the list
    lines = [row_to_md(table[0])]

    # count the cells and create seperator
    seperator = "|" + "---|"*len(table[0])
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
    table_dict = []
    with pdfplumber.open(file_path) as pdf:
        for page_num, page in enumerate(pdf.pages, start=1):
            tables = page.extract_tables()

            for table in tables:
                entry = {'page': page_num, 'table': table_to_md(table)}
                table_dict.append(entry)
    return table_dict

def entries_to_md(entries: list[dict]) -> str:
    return "\n\n".join(f"page:{entry['page']}\n{entry['table']}" for entry in entries)