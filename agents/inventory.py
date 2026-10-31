"""Where a case folder is, and how to read the form inside it.

The folder walk is in `archived/inventory_walk.py`.
"""

import json
from pathlib import Path
from .schema import CaseInput
HERE = Path(__file__).resolve()
REPO_ROOT = HERE.parent.parent

# Every case folder lives here, one per applicant.
RAW_DIR = REPO_ROOT / "Raw Files"

CASE_INPUT = "case_input.json"


def case_dir(named: str | Path) -> Path:
    """One case folder, named either by its case id or by a path to it.

    Here rather than in each `__main__` because the entry points disagreed about
    which they took, and the failure was quiet in the worst way: a bare
    `C-2026-S1-L0` built as `Path(...)` resolves against the current directory,
    so `load_case_input` reported a missing `case_input.json` under the repo root
    instead of saying the folder was wrong. A name with no directory part is a
    case id and belongs under `RAW_DIR`; anything else is a path and is left
    alone, so `Raw Files/C-...` and an absolute path both still work.
    """
    path = Path(named)
    return RAW_DIR / path if path.parent == Path(".") else path


def load_case_input(case_dir: Path) -> CaseInput:
    """Read and validate one case's filled form."""
    path = case_dir.resolve() / CASE_INPUT
    if not path.is_file():
        raise FileNotFoundError(f"no {CASE_INPUT} for this case: {path}")

    return CaseInput.model_validate_json(path.read_text(encoding="utf-8"))


def case_corp_name(case_dir: Path) -> str | None:
    """The company name (회사명) whose documents belong in this case folder.

    Read as a raw JSON key rather than through `load_case_input`, deliberately:
    routing a download must work against a half-filled form. Requiring a valid
    `CaseInput` here would mean a filing could not be fetched until every
    unrelated field — bureau grades, appraised value (감정평가액) — had already
    been entered.

    Returns None when the folder has no form or the form names no company: an
    unrouted folder is a fact to report, not an error to raise here.
    """
    path = case_dir.resolve() / CASE_INPUT
    if not path.is_file():
        return None

    return json.loads(path.read_text(encoding="utf-8")).get("corp_name")
