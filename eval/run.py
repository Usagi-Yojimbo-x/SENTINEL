from agents.intake_agent import run_intake
from pathlib import Path

# set the paths
HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

if __name__ == '__main__':
    pdf = REPO_ROOT / "Raw Files" / "[에이유씨]감사보고서(2026.07.31).pdf"
    response = run_intake(pdf)

    json_str = response.model_dump_json(indent=2)

    Path(HERE / "runs").mkdir(parents=True, exist_ok=True)
    Path(HERE / "runs" / f"{pdf.stem}.json").write_text(json_str, encoding="utf-8")
