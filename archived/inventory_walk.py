"""Walking a case folder: hashing every file and classifying what it is.

Archived with the filing-extraction path, which was the only consumer. Nothing
on the live path opens a case folder for anything but its `case_input.json`;
`agents/inventory.py` keeps that half.

`classify_file` routes on the extracted text rather than the extension, because
a 사업자등록증 arrives as a photo or as an image-only PDF and `kind == "pdf"`
never implied a text layer.
"""

import hashlib
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal

import pdfplumber
from pydantic import BaseModel

from agents.inventory import RAW_DIR, REPO_ROOT  # noqa: F401


KIND = Literal["pdf", "image", "xml"]
DOC_TYPE = Literal[
    "audit_report", "business_registration", "vat_revenue", "unknown"
]


class FileRecord(BaseModel):
    name: str
    path: Path
    kind: KIND
    hash: str
    type: DOC_TYPE = "unknown"


def walk_inventory(case_dir: Path) -> list[FileRecord]:
    case_dir = case_dir.resolve()
    # Missing folders glob to [] and resolve without error, so an empty result
    # would otherwise be indistinguishable from an empty case. Report the
    # resolved path — it shows where we actually looked when cwd is wrong.
    if not case_dir.is_dir():
        raise NotADirectoryError(f"case folder not found: {case_dir}")

    files = []
    for path in sorted(case_dir.glob("*")):
        if not path.is_file():
            continue
        if path.name.startswith("."):
            continue

        suffix = path.suffix[1:].lower()
        if suffix == "pdf":
            kind = "pdf"
        elif suffix in ("jpg", "jpeg", "png"):
            kind = "image"
        elif suffix == "xml":
            # A filing downloaded from DART's OpenAPI. Richer than its PDF —
            # see agents/dart_xml.py.
            kind = "xml"
        else:
            # Intake accepts pdf, image, and DART xml, so anything else in the
            # folder isn't part of the application.
            continue

        file_info = {
            "name": unicodedata.normalize("NFC", path.name),
            "path": path.relative_to(REPO_ROOT),
            "kind": kind,
        }

        with path.open("rb") as f:
            file_info["hash"] = hashlib.file_digest(f, "sha256").hexdigest()

        file_info = FileRecord(**file_info)

        file_info.type = classify_file(file_info)
        files.append(file_info)

    return files


# The form, one per case folder. `walk_inventory` ignores any suffix outside
# pdf/jpg/jpeg/png/xml, so it sits here without ever becoming a FileRecord.


def classify_file(file: FileRecord) -> DOC_TYPE:
    # Records store paths relative to REPO_ROOT, so rejoin before opening —
    # otherwise this only works when cwd happens to be the repo root.
    path = REPO_ROOT / file.path

    if file.kind == "pdf":
        with pdfplumber.open(path) as pdf:
            text = pdf.pages[0].extract_text() or ""
    elif file.kind == "xml":
        # DART names the filing in the document header, so classification never
        # has to guess from the filename the way an image does.
        root = ET.parse(path).getroot()
        text = " ".join(
            (el.text or "") for el in root.iter() if el.tag in ("DOCUMENT-NAME", "TITLE")
        )
    else:
        # No text layer to read, so the filename is the only free signal.
        text = file.name

    if "감사보고서" in text:
        return "audit_report"
    if "사업자등록증" in text or "business_registration" in text:
        return "business_registration"
    # The VAT tax-base certificate (과세표준증명) is filed under two names:
    # 부가가치세과세표준증명원 and the shorter 증명서 wording. Match the stem.
    if "과세표준증명" in text or "vat_revenue" in text:
        return "vat_revenue"
    return "unknown"


if __name__ == "__main__":
    files = walk_inventory(REPO_ROOT / "Raw Files" / "Case1")
    print(files)
