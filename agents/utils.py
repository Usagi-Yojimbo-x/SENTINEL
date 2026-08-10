import base64
import hashlib
import json
import yaml
from pathlib import Path
import pdfplumber
from pydantic import BaseModel


def load_config(path: Path) -> dict:
    """Load a YAML config file into a dict."""
    with open(path) as f:
        return yaml.safe_load(f)


MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".pdf": "application/pdf",
}


def file_to_b64(file_path: Path) -> str:
    """Read a file and return its bytes base64-encoded as text."""
    return base64.b64encode(file_path.read_bytes()).decode()


def mime_for(file_path: Path) -> str:
    """Return the MIME type for a file's extension, raising on unsupported ones."""
    mime = MIME_TYPES.get(file_path.suffix.lower())
    if mime is None:
        raise ValueError(f"unsupported file type: {file_path}")
    return mime


def cache_key(
    file_hash: str, model_id: str, prompt: str, schema: type[BaseModel]
) -> str:
    """Hash file, model, prompt, and schema into one cache filename."""
    # Hash the prompt and the schema themselves instead of a hand-maintained
    # version number — editing either invalidates the entry on its own, so a
    # stale answer can't survive a prompt tweak nobody remembered to bump.
    parts = [
        file_hash,
        model_id,
        prompt,
        json.dumps(schema.model_json_schema(), sort_keys=True),
    ]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def cache_read(cache_dir: Path, key: str) -> dict | None:
    """Return the cached payload for `key`, or None if it isn't cached yet."""
    path = cache_dir / f"{key}.json"
    if not path.exists():
        return None
    with path.open() as f:
        return json.load(f)


def cache_write(cache_dir: Path, key: str, payload: dict) -> None:
    """Write `payload` to the cache under `key`, creating the directory if needed."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    # ensure_ascii=False so Korean stays readable on disk.
    with (cache_dir / f"{key}.json").open("w") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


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
