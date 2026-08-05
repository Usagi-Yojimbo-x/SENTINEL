from pathlib import Path
from eval.score import normalize
import json

# Resolve paths relative to this file so the module works regardless of CWD.
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

# name -> (operand keys, formula). The formula's parameters are the operands in
# the same order, so a mismatch is a TypeError on the spot instead of silently
# wrong arithmetic. Every ratio is a percentage.
RATIOS = {
    'current_ratio': (('current_assets', 'current_liabilities'),
                      lambda ca, cl: ca / cl * 100),
    'quick_ratio': (('current_assets', 'inventory', 'current_liabilities'),
                    lambda ca, inv, cl: (ca - inv) / cl * 100),
    'debt_to_equity': (('total_liabilities', 'total_equity'),
                       lambda tl, te: tl / te * 100),
    'equity_ratio': (('total_equity', 'total_assets'),
                     lambda te, ta: te / ta * 100),
}

def ratios(bal_sheet) -> dict[str, float]:
    norm_val, probs = normalize(bal_sheet)

    _ratios = {}
    for name, (parts, formula) in RATIOS.items():
        ratio = formula(*[norm_val[key] for key in parts])
        _ratios[name] = round(ratio, 2)

    return _ratios

# Later, to read all data from all the files and pass all identities
# to calculate ratios, read from cross-files
def calc_ratios(files_path: Path) -> list[dict | None]:
    all_ratios = []
    for run_file in sorted(files_path.glob("*.json")):
        data = json.loads(run_file.read_text(encoding="utf-8"))
        doc_key = run_file.stem

        balance_sheet = data['balance_sheet']

        all_ratios.append({doc_key: ratios(balance_sheet)})

    return all_ratios

if __name__=="__main__":
    ratios = calc_ratios(REPO_ROOT / "eval" / "runs")
    print(ratios)