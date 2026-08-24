from pathlib import Path
from dataclasses import dataclass
from typing import Literal
import json

HERE = Path(__file__).resolve().parent
# path to the directory containing the JSON files
files_path = HERE / "runs"

UNIT_SCALE = {
    "원": 1,
    "천원": 1000,
    "만원": 10000,
    "백만원": 1000000,
}


@dataclass
class Invariant:
    name: str
    status: Literal["pass", "fail", "skip"]
    detail: str = ""


def normalize(bal_sheet: dict) -> tuple[dict[str, int], list[Invariant]]:
    """
    Scale the values in the balance sheet to integer won.
    Args:
        bal_sheet: Dict of balance sheet items.

    Returns:
        Tuple of normalized values: dict(str, int) and a list of problems: list[Invariant].
    """
    norm_values, problems = {}, []
    for key, item in bal_sheet.items():
        # Skip missing values.
        if item is None:
            continue
        scale = UNIT_SCALE.get(item["unit"])

        # add unknown unit to the list of problems
        if scale is None:
            problems.append(
                Invariant(f"unit:{key}", "fail", f"unknown unit {item['unit']!r}")
            )
            continue
        # normalize the value
        norm_values[key] = scale * item["value"]

    return norm_values, problems


# (name, total, parts) — each total must equal the sum of its parts.
IDENTITIES = [
    ("assets_balance", "total_assets", ("total_liabilities", "total_equity")),
    ("assets_split", "total_assets", ("current_assets", "noncurrent_assets")),
    (
        "liabilities_split",
        "total_liabilities",
        ("current_liabilities", "noncurrent_liabilities"),
    ),
]


def check(bal_sheet: dict) -> list[Invariant]:
    """Run every invariant over one balance sheet. Reports, never prints."""
    norm_values, problems = normalize(bal_sheet)
    results = list(problems)

    for name, total, parts in IDENTITIES:
        # Presence first: a missing operand makes the identity unevaluable,
        # not false. Collect the names so the skip can say which.
        missing = [key for key in (total, *parts) if key not in norm_values]
        if missing:
            results.append(Invariant(name, "skip", f"missing {', '.join(missing)}"))
            continue

        lhs = norm_values[total]
        rhs = sum(norm_values[key] for key in parts)
        if lhs == rhs:
            results.append(Invariant(name, "pass"))
        else:
            results.append(
                Invariant(name, "fail", f"{lhs:,} != {rhs:,} (off by {lhs - rhs:,})")
            )

    return results


def statements(data: dict) -> list[tuple[int | None, dict]]:
    """(fy, balance_sheet) for every fiscal year in a run.

    A 감사보고서 prints 당기 and 전기, so one run holds more than one year.
    """
    return [(s["fy"], s["balance_sheet"]) for s in data["financials"]["statements"]]


def report(files_path: Path) -> None:
    for run_file in sorted(files_path.glob("*.json")):
        doc_key = run_file.stem
        data = json.loads(run_file.read_text(encoding="utf-8"))

        for fy, bal_sheet in statements(data):
            results = check(bal_sheet)
            # count failed checks
            failed = sum(1 for r in results if r.status == "fail")

            print(f"\n{doc_key} FY{fy} — {failed} failed / {len(results)} checks")
            for r in results:
                print(
                    f"  [{r.status:4}] {r.name}" + (f" — {r.detail}" if r.detail else "")
                )


if __name__ == "__main__":
    report(files_path)
