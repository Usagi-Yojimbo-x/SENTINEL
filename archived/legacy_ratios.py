"""Legacy ratios over saved runs — current, quick, debt-to-equity, equity.

Archived, not deleted. It walks `eval/runs/`, which PROJECT_SPEC §13 records as
frozen: `eval/run.py` was their only writer and is gone, so nothing produces new
input for this and nothing on the live path consumes its output.

The formula table it uses did **not** come with it. `RATIOS` and `ratios()` stay
in `agents/tools/ratios.py` because V-21's `debt_ratio` delegates to them for the
non-positive-denominator guard, and that guard must live in exactly one place.
This file is the half that was genuinely unused — the walk, not the arithmetic.

Run it, if you ever need to, with the repo root on the path:

    uv run python -m archived.legacy_ratios
"""

import json
from pathlib import Path

from agents.tools.ratios import ratios
from eval.score import statements

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent


def calc_ratios(files_path: Path) -> dict[str, dict[int | None, dict]]:
    """Ratios per document, per fiscal year."""
    all_ratios = {}
    for run_file in sorted(files_path.glob("*.json")):
        data = json.loads(run_file.read_text(encoding="utf-8"))
        doc_key = run_file.stem

        all_ratios[doc_key] = {
            fy: ratios(bal_sheet) for fy, bal_sheet in statements(data)
        }

    return all_ratios


if __name__ == "__main__":
    for doc_key, by_fy in calc_ratios(REPO_ROOT / "eval" / "runs").items():
        print(f"--- {doc_key}")
        for fy, values in sorted(by_fy.items(), key=lambda kv: kv[0] or 0):
            print(f"  FY{fy}: {values}")
