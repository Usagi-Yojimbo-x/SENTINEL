from pathlib import Path
import unicodedata
from typing import Literal
import hashlib
import pdfplumber
from pydantic import BaseModel

HERE = Path(__file__).resolve()
REPO_ROOT = HERE.parent.parent

KIND = Literal["pdf", "image"]
DOC_TYPE = Literal["audit_report", "business_registration", "unknown"]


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
        else:
            # Intake only accepts pdf and image uploads, so anything else in the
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


def classify_file(file: FileRecord) -> DOC_TYPE:
    # Records store paths relative to REPO_ROOT, so rejoin before opening —
    # otherwise this only works when cwd happens to be the repo root.
    path = REPO_ROOT / file.path

    if file.kind == "pdf":
        with pdfplumber.open(path) as pdf:
            text = pdf.pages[0].extract_text() or ""
    else:
        # No text layer to read, so the filename is the only free signal.
        text = file.name

    if "감사보고서" in text:
        return "audit_report"
    if "사업자등록증" in text or "business_registration" in text:
        return "business_registration"
    return "unknown"


if __name__ == "__main__":
    files = walk_inventory(REPO_ROOT / "Raw Files" / "Case1")
    print(files)
